from steward import clock, gateway_name
import json
import os
from pathlib import Path

import typer
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from steward.app_settings import AppSettings, apply_effective, zone_needed
from steward.auth import reset, users
from steward.books.guard import CREATED, PartialInstall, read_layout, refuse_partial, refuse_unsafe
from steward.books.run_lock import RUNNING, AlreadyRunning, hold
from steward.books.registry import BookRegistry, DirectoryUnavailable
from steward.books.service import BookRefused, add_membership, create_book
from steward.db.engine import WrongKey, check_key
from steward.db.keys import KeyMissing, ensure_key, ensure_key_file, new_key
from steward.services import restore_check
from steward.settings import Settings

app = typer.Typer(no_args_is_help=True, help="Steward household finance vault", pretty_exceptions_show_locals=False)


OWN_SETTINGS = {"env", "allowed_hosts", "gateway_name", "timezone", "backup_at", "backup_ping_url", "backup_dir_shown",
                "restore_from_shown"}     # settings whose refusal is one plain line, not a traceback (spec 2026-11-05, s. 7)


def _settings() -> Settings:
    """Settings, with the gateway's name and the time zone in effect for this command."""
    try:
        s = Settings()
    except ValidationError as e:
        mine = [x for x in e.errors() if x["loc"] and x["loc"][0] in OWN_SETTINGS]
        if not mine:
            raise
        typer.echo(mine[0]["msg"].removeprefix("Value error, "))
        raise typer.Exit(1)
    gateway_name.configure(s.gateway_name)
    clock.configure(s.timezone)
    return s


def _books(s: Settings, require_db: bool = True, prepare: bool = True) -> BookRegistry:
    """The open books. prepare=False skips start-up's Alembic runs and backfills, so nothing is written: the
    directory must already exist and open with the key, and each book is opened when first asked for."""
    try:
        refuse_unsafe(read_layout(s), s)
        books = BookRegistry(s)
    except (PartialInstall, KeyMissing) as e:
        typer.echo(str(e))
        raise typer.Exit(1)
    if require_db and not (s.directory_path.exists() or s.db_path.exists()):
        typer.echo(f"No database at {s.db_path}. Run `steward migrate` first.")
        raise typer.Exit(1)
    if not prepare:
        if not s.directory_path.exists():  # opening it would make an empty file in its place
            typer.echo(f"No directory at {s.directory_path}. Start Steward or run `steward migrate` first.")
            raise typer.Exit(1)
        try:
            check_key(books.directory)
        except WrongKey:
            books.dispose()
            typer.echo(f"The key at {s.key_path} doesn't open {s.directory_path}.")
            raise typer.Exit(1)
        apply_effective(AppSettings(s, books.directory, books.master))
        return books
    try:
        books.prepare()
    except DirectoryUnavailable as e:
        typer.echo(str(e))
        raise typer.Exit(1)
    apply_effective(AppSettings(s, books.directory, books.master))
    return books


def _ours(books: BookRegistry):
    return books.engine_for(books.book("ours"))


def _limits_warning() -> None:
    """Investment views spec: when this year's contribution limits aren't in Steward yet, say so where the household will see it."""
    from steward.deps import today
    from steward.services.limits import cli_warning
    msg = cli_warning(today())
    if msg:
        typer.echo(msg)


def _key(s: Settings) -> str:
    """The key, made if it isn't there: in STEWARD_KEY_FILE when that's set (refused when others can read it, and
    explained when it can't be written), else <data dir>/steward.key. Never printed, and never made beside books."""
    try:
        refuse_unsafe(read_layout(s), s)
        return ensure_key_file(s.key_path) if s.key_file is not None else ensure_key(s.key_path)
    except (PartialInstall, KeyMissing) as e:
        typer.echo(str(e))
        raise typer.Exit(1)


@app.command()
def init_key():
    """Create the database encryption key if it doesn't exist."""
    s = _settings()
    _key(s)
    typer.echo(f"Key ready at {s.key_path}")


@app.command()
def keygen():
    """Print a new encryption key for STEWARD_KEY_FILE (a Docker secret, say). Writes nothing."""
    typer.echo(new_key())


@app.command()
def migrate():
    """Create or upgrade the directory and every book."""
    books = _books(_settings(), require_db=False)
    try:
        bad = [(b.slug, books.unavailable[b.id]) for b in books.books(include_samples=True) if b.id in books.unavailable]
    finally:
        books.dispose()
    for slug, reason in bad:
        typer.echo(f"Book {slug} couldn't be opened or upgraded: {reason}")
    if bad:
        raise typer.Exit(1)
    typer.echo("Database is up to date.")
    _limits_warning()


@app.command()
def setup(as_json: bool = typer.Option(False, "--json", help="Print one line of JSON for a program to read: "
                                       '{"link": ..., "local_link": ..., "zone_set": ...}, or {"already": true} '
                                       "with exit 3.")):
    """First run: make the key (in STEWARD_KEY_FILE if set), set up the database, and print a one-time link to make
    the first account. The link works once, for 30 minutes; running this again closes it. Refuses once anyone has an
    account. --json also gives the link at http://localhost, for the manager to open on this computer whatever
    STEWARD_BASE_URL says (simple install project 5)."""
    from steward.auth import setup_link
    s = _settings()
    _key(s)
    books = _books(s, require_db=False)
    try:
        with Session(books.directory) as ddb:
            try:
                token = setup_link.issue(ddb, clock.now())
            except setup_link.AlreadySetUp:
                if as_json:
                    typer.echo(json.dumps({"already": True}))
                    raise typer.Exit(3)
                typer.echo(setup_link.ALREADY_CLI)
                raise typer.Exit(1)
        unset = zone_needed(AppSettings(s, books.directory, books.master))
    finally:
        books.dispose()
    link = f"{s.base_url.rstrip('/')}/setup#{token}"
    if as_json:
        local_link = f"http://localhost:{s.port}/setup#{token}"
        typer.echo(json.dumps({"link": link, "local_link": local_link, "zone_set": not unset}))
        return
    typer.echo(setup_link.ZONE_NOT_SET if unset else f"Time zone: {clock.household_tz().key}")
    typer.echo(f"Open this within {setup_link.TTL_MINUTES} minutes to make the first account:\n\n"
               f"    {link}\n\n"
               "It works once. Run the same command again for a new link.")


@app.command()
def create_user(username: str, email: str, display_name: str,
                password: str = typer.Option(None, prompt=True, hide_input=True, confirmation_prompt=True),
                book: str = typer.Option("ours", "--book", help="Book to add them to"),
                role: str = typer.Option("manager", "--role", help="manager or viewer")):
    """Add a household member."""
    if role not in ("manager", "viewer"):
        typer.echo("Choose manager or viewer.")
        raise typer.Exit(1)
    books = _books(_settings())
    try:
        target = books.book(book)
        if target is None:
            typer.echo(f"No book {book}.")
            raise typer.Exit(1)
        with Session(books.directory) as db:
            try:
                u = users.create_user(db, username, email, display_name, password)
            except users.UserExists:
                typer.echo(f"{username} already exists.")
                raise typer.Exit(1)
            except users.WeakPassword as e:
                typer.echo(str(e))
                raise typer.Exit(1)
            add_membership(db, u.id, target.id, role, by=None, note="steward create-user", welcomed=True)
            db.commit()
    finally:
        books.dispose()
    typer.echo(f"Created {username.lower()}")


STDIN_JSON_MAX = 16_384     # bytes of the one line `reset-password --stdin-json` reads


def _stdin_json_line(obj: dict, code: int) -> None:
    typer.echo(json.dumps(obj))
    raise typer.Exit(code)


def _read_name_and_password() -> tuple[str, str] | None:
    """The one JSON line on standard input: an object with exactly `username` and `password`, both strings."""
    import sys
    raw = sys.stdin.buffer.readline(STDIN_JSON_MAX + 1).rstrip(b"\r\n")
    if not raw or len(raw) > STDIN_JSON_MAX:
        return None
    try:
        got = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):      # not JSON, not UTF-8, or nested too deep
        return None
    finally:
        raw = None
    if not isinstance(got, dict) or set(got) != {"username", "password"}:
        return None
    if not isinstance(got["username"], str) or not isinstance(got["password"], str):
        return None
    return got["username"], got["password"]


@app.command()
def reset_password(username: str = typer.Argument(None), password: str = typer.Option(None),
                   stdin_json: bool = typer.Option(False, "--stdin-json", help="Read one JSON line {username, password} "
                                                   "from standard input, answer in one JSON line, never prompt.")):
    """Set a new password for a member, remove their passkeys and sign them out everywhere (last resort if both are
    locked out)."""
    if stdin_json:
        if username is not None or password is not None:
            _stdin_json_line({"error": "bad_input"}, 2)
        given = _read_name_and_password()
        if given is None:
            _stdin_json_line({"error": "bad_input"}, 2)
        username, password = given
        given = None
    elif username is None:
        raise typer.BadParameter("Missing argument 'USERNAME'.")
    elif password is None:
        password = typer.prompt("Password", hide_input=True, confirmation_prompt=True)
    books = _books(_settings())
    try:
        with Session(books.directory) as db:
            u = users.find_user(db, username)
            if u is None:
                if stdin_json:
                    _stdin_json_line({"error": "no_user"}, 1)
                typer.echo(f"No user {username}.")
                raise typer.Exit(1)
            try:
                users.set_password(db, u, password)
            except users.WeakPassword as e:
                if stdin_json:
                    _stdin_json_line({"error": "weak", "message": str(e)}, 1)
                typer.echo(str(e))
                raise typer.Exit(1)
            finally:
                password = None
            gone = reset.start_clean(db, u.id, clock.now())
    finally:
        books.dispose()
    if stdin_json:
        _stdin_json_line({"ok": True, "passkeys_removed": gone}, 0)
    typer.echo(f"Password updated. Signed out everywhere, and {gone} passkey{'' if gone == 1 else 's'} removed.")


def _finish_new_pc_restore(s: Settings) -> None:
    """A restore on a new computer that the first run armed (services/new_pc_restore.py) is finished, or dropped,
    before anything is opened. One plain line says which; never a key. A swap's journal left after that stops serve
    there, exit 1: the books may be partly moved out, and nothing may start fresh over them."""
    from steward.auth import setup_link
    from steward.services import new_pc_restore
    if not new_pc_restore.pending(s):
        return

    def has_people() -> bool:
        books = _books(s, prepare=False)
        try:
            with Session(books.directory) as ddb:
                return setup_link.has_people(ddb)
        finally:
            books.dispose()

    result = new_pc_restore.finish(s, clock.now(), has_people=has_people)
    st = new_pc_restore.status(s)
    if result == "done":
        typer.echo(new_pc_restore.DONE_LINE.format(stamp=st["stamp"]))
        if st["without"]:
            typer.echo(new_pc_restore.without_line(st["without"]))
    elif result == "stuck":
        typer.echo(new_pc_restore.STUCK_LINE)
    elif result == "failed" and (st["state"] == "waiting" or st["refused"] == "unfinished"):
        typer.echo(new_pc_restore.UNFINISHED_LINE)
    elif result == "failed":
        typer.echo(new_pc_restore.FAILED_LINE.format(why=new_pc_restore.WORDS[st["refused"] or "interrupted"]))
    if new_pc_restore.half_done(s):
        raise typer.Exit(1)


@app.command()
def serve():
    """Run the web app. On an empty data folder, first make the key and empty books (spec 8.5); a folder holding part
    of an install is refused."""
    import uvicorn
    from steward import logs
    from steward.app import create_app
    from steward.services import scheduled_backup
    from steward.services.restore import clear_checks
    s = _settings()
    clear_checks(s.data_dir)            # a check killed partway leaves its folder; nothing runs beside serve yet
    _finish_new_pc_restore(s)
    layout = read_layout(s)
    if layout.empty:
        _key(s)
        books = _books(s, require_db=False)
    else:
        try:
            refuse_partial(layout, s)
        except PartialInstall as e:
            typer.echo(str(e))
            raise typer.Exit(1)
        books = _books(s)   # the key, the database and the directory are there and open (or a plain error)
    try:
        backup_line = scheduled_backup.backup_line(s, AppSettings(s, books.directory, books.master))
        if s.env == "prod":
            from steward.auth.demo_guard import REFUSED, demo_login_left
            with Session(books.directory) as ddb:
                left = demo_login_left(ddb)
            if left is not None:
                typer.echo(REFUSED.format(username=left))
                raise typer.Exit(1)
    finally:
        books.dispose()
    _limits_warning()
    typer.echo(f"Gateway name: {gateway_name.current()}")
    typer.echo(f"Time zone: {clock.household_tz().key}")
    typer.echo(backup_line)
    if layout.empty:
        typer.echo(CREATED.format(data_dir=s.data_dir))
    logs.configure()
    try:
        with hold(s.data_dir):
            uvicorn.run(create_app(s), host=s.host, port=s.port, proxy_headers=True,
                        forwarded_allow_ips=s.trusted_proxies, access_log=False, log_config=None)
    except AlreadyRunning:
        typer.echo(RUNNING.format(data_dir=s.data_dir))
        raise typer.Exit(1)


@app.command()
def seed_demo(years: int = 2, seed: int = 7, force: bool = False):
    """Load the fake demo household. Never run this against real data."""
    from sqlalchemy import func, select
    from steward.db.models import Transaction
    from steward.demo import mark_profiles_seen, seed as do_seed, seed_people
    s = _settings()
    if s.env == "prod" and os.environ.get("STEWARD_ALLOW_DEMO") != "1":
        typer.echo("Refusing to seed demo data into a production vault. "
                   "Set STEWARD_ALLOW_DEMO=1 on a throwaway database to override.")
        raise typer.Exit(1)
    books = _books(s)
    try:
        with Session(_ours(books)) as db:
            if not force and db.scalar(select(func.count()).select_from(Transaction)):
                typer.echo("Database already has transactions. Use --force on a throwaway database only.")
                raise typer.Exit(1)
            try:
                counts = do_seed(db, years=years, seed=seed)
            except (users.UserExists, IntegrityError) as e:
                db.rollback()
                typer.echo(f"Could not seed: {e}. Use a fresh database.")
                raise typer.Exit(1)
        with Session(books.directory) as ddb:
            people = seed_people(ddb, books.book("ours").id)
        with Session(_ours(books)) as db:
            mark_profiles_seen(db, people)
    finally:
        books.dispose()
    typer.echo(f"Seeded demo household: {counts}")


@app.command()
def backup(dir: Path = typer.Option(None, "--dir", help="Where to write copies (default: STEWARD_BACKUP_DIR, else <data dir>/backups)")):
    """Write an encrypted copy of the directory and of every book, keeping the 14 newest of each."""
    from steward.services import backup as svc
    s = _settings()
    books = _books(s)
    try:
        written, skipped = svc.backup_all(books, (dir if dir is not None else s.backups_dir).resolve())
    except svc.NothingToBackUp:
        typer.echo(svc.NOTHING)             # nothing was wrong: an install with no account isn't backed up
        return
    except ValueError as e:
        typer.echo(str(e))
        raise typer.Exit(1)
    finally:
        books.dispose()
    for p in written:
        typer.echo(str(p))
    for line in skipped:
        typer.echo(line)


@app.command()
def paths(as_json: bool = typer.Option(False, "--json", help="One line of JSON for a program to read.")):
    """Where the data, the key and the backups are. Reads settings only: opens no book and no key."""
    s = _settings()
    out = {"data_dir": str(s.data_dir), "key_path": str(s.key_path), "backups_dir": str(s.backups_dir)}
    if as_json:
        typer.echo(json.dumps(out))
        return
    for k, v in out.items():
        typer.echo(f"{k}\t{v}")


# The commands the setup window may call; the manager asks before it relies on one (older images lack some).
CAPABILITIES = ["paths", "backups", "restore", "remove-kept", "reset-password-stdin", "people-json", "restore-new",
                "window-notice"]


@app.command()
def capabilities(as_json: bool = typer.Option(False, "--json", help="One line of JSON for a program to read.")):
    """The commands the setup window may call on this version."""
    if as_json:
        typer.echo(json.dumps({"commands": CAPABILITIES}))
        return
    for c in CAPABILITIES:
        typer.echo(c)


@app.command("restore-new-status")
def restore_new_status(as_json: bool = typer.Option(False, "--json", help="One line of JSON for a program to read.")):
    """Where a restore on a new computer stands, for the setup window. Runs beside a serving Steward and writes
    nothing. The window also asks it of a runner while Steward is down or starting, so while a restore is pending the
    books are never opened: they may be moving, and between the swap and the key's rename they open only with the
    key that waits. `journal` says a swap was cut off and its journal is there: that is what `steward restore
    --resume` finishes. A restore that waits or stopped with no journal is finished by Steward's own start alone."""
    import os
    from steward.auth import setup_link
    from steward.services import new_pc_restore
    s = _settings()
    st = new_pc_restore.status(s)
    # Half done: someone's books are being put back here, so this install isn't an empty one. Armed and waiting for
    # the start: nobody had an account when the key was taken.
    people = st["refused"] in new_pc_restore.HALTED_CODES or new_pc_restore.half_done(s)
    if not people and not new_pc_restore.pending(s) and s.directory_path.exists():
        books = _books(s, prepare=False)
        try:
            people = setup_link.has_people_in(books.directory)
        finally:
            books.dispose()
    found = new_pc_restore.runs(s)
    folder = s.restore_from is not None and s.restore_from.is_dir() and os.access(s.restore_from, os.R_OK | os.X_OK)
    out = {"people": people, "state": st["state"], "refused": st["refused"], "folder": folder,
           "runs": len(found), "newest": found[0]["made_at"] if found else None,
           "journal": new_pc_restore.half_done(s)}
    if as_json:
        typer.echo(json.dumps(out))
        return
    for k, v in out.items():
        typer.echo(f"{k}: {json.dumps(v)}")


@app.command("backups")
def backups_cmd(dir: Path = typer.Option(None, "--dir", help="The backup folder (default: STEWARD_BACKUP_DIR, else <data dir>/backups)"),
                as_json: bool = typer.Option(False, "--json", help="One line of JSON for a program to read.")):
    """The backup runs and the kept sets in the backup folder, newest first. Reads names only."""
    from steward.services.backup import list_runs
    from steward.services.restore import kept as kept_sets
    s = _settings()
    folder = (dir if dir is not None else s.backups_dir)
    runs = list_runs(folder)
    kept = kept_sets(s)
    if as_json:
        typer.echo(json.dumps({"folder": s.backups_dir_label, "runs": runs, "kept": kept}))
        return
    for r in runs:
        typer.echo(f"{r['made_at']}\t{r['files']} files")
    for k in kept:
        typer.echo(f"kept {k['id']}\t{k['made_at']}\t{k['restored']}")


def _refused(as_json: bool, code: str, message: str) -> None:
    typer.echo(json.dumps({"refused": code, "message": message}) if as_json else message)
    raise typer.Exit(1)


def _restored_lines(r, as_json: bool) -> None:
    if as_json:
        typer.echo(json.dumps({"restored": r.restored.tag, "kept": r.kept, "books": r.books, "files": r.files,
                               "files_missing": r.files_missing}))
        return
    typer.echo(f"Restored {r.restored.words}: {r.books} book{'' if r.books == 1 else 's'}, {r.files} "
               f"file{'' if r.files == 1 else 's'}.")
    if r.files_missing:
        typer.echo(f"{r.files_missing} file{' was' if r.files_missing == 1 else 's were'} in neither the backup nor "
                   "your books.")
    typer.echo(f"Your books as they were are kept in replaced/{r.kept}. To put them back: steward restore --kept "
               f"{r.kept}.")


@app.command("restore")
def restore_cmd(
    stamp: str = typer.Option(None, "--stamp", envvar="STEWARD_RESTORE_STAMP", show_envvar=False,
                              help="The backup run to restore, as its stamp (default: the newest)"),
    kept: str = typer.Option(None, "--kept", envvar="STEWARD_RESTORE_KEPT", show_envvar=False,
                             help="A kept set in replaced/ to put back instead"),
    check: bool = typer.Option(False, "--check", help="Check that it would restore whole, and change nothing"),
    resume: bool = typer.Option(False, "--resume", help="Finish a restore that was cut off"),
    dir: Path = typer.Option(None, "--dir", help="The backup folder (default: STEWARD_BACKUP_DIR, else <data dir>/backups)"),
    as_json: bool = typer.Option(False, "--json", help="One line of JSON for a program to read."),
):
    """Put back a whole backup run (or a kept set) with this install's key. The books it replaces are kept in
    replaced/<stamp> in the data folder until you remove them. Steward must be stopped; --check runs beside it."""
    from steward.db.keys import read_key
    from steward.services import restore as rs
    if (stamp and kept) or (resume and (stamp or kept or check)):
        typer.echo("Choose one of --stamp, --kept and --resume." if not (stamp and kept)
                   else "Choose --stamp or --kept, not both.")
        raise typer.Exit(2)
    s = _settings()
    if dir is not None:
        s = s.model_copy(update={"backup_dir": dir.resolve()})
    try:
        if resume:
            r = rs.resume(s)
            if r is None:
                typer.echo(json.dumps({"restored": None}) if as_json else "No restore to finish.")
                return
            _restored_lines(r, as_json)
            return
        if not s.key_path.is_file():
            raise rs.RestoreRefused("no_install", f"There's no Steward install in {s.data_dir}: no key at {s.key_path}.")
        try:
            master = read_key(s.key_path, private=s.key_file is not None)
        except KeyMissing as e:
            raise rs.RestoreRefused("no_install", str(e)) from None
        source = rs.Source("kept", kept) if kept else rs.Source("stamp", stamp) if stamp else rs.newest(s)
        if check:
            n = rs.check(s, source, master=master)
            typer.echo(json.dumps({"ok": True, "books": n}) if as_json
                       else f"{source.words.capitalize()} would restore whole: {n} book{'' if n == 1 else 's'}.")
            return
        r = rs.restore(s, source, master=master, now=clock.now())
    except rs.RestoreRefused as e:
        _refused(as_json, e.code, e.message)
    finally:
        master = None
    _restored_lines(r, as_json)


@app.command("keep")
def keep_cmd(as_json: bool = typer.Option(False, "--json", help="One line of JSON for a program to read.")):
    """Keep a copy of the books as they are in replaced/ in the data folder, as a restore keeps the books it replaces.
    The setup window makes one before it updates an install with no account yet, which isn't backed up, and removes it
    once the update is done. Steward must be stopped."""
    from steward.services import restore as rs
    s = _settings()
    try:
        kept_id = rs.keep(s, now=clock.now())
    except rs.RestoreRefused as e:
        _refused(as_json, e.code, e.message)
    typer.echo(json.dumps({"kept": kept_id}) if as_json else f"Your books as they are now are kept in replaced/{kept_id}. "
               f"To put them back: steward restore --kept {kept_id}.")


@app.command("remove-kept")
def remove_kept_cmd(kept_id: str = typer.Argument(None, metavar="ID", envvar="STEWARD_KEPT_ID", show_envvar=False,
                                                  help="The kept set's id, as steward backups lists it"),
                    as_json: bool = typer.Option(False, "--json", help="One line of JSON for a program to read.")):
    """Delete one kept set from replaced/ in the data folder. It can't be undone."""
    from steward.services import restore as rs
    s = _settings()
    try:
        rs.remove_kept(s, kept_id or "")
    except rs.RestoreRefused as e:
        _refused(as_json, e.code, e.message)
    typer.echo(json.dumps({"removed": kept_id}) if as_json else f"Removed replaced/{kept_id}.")


@app.command("restore-check")
def restore_check_cmd(
    dir: Path = typer.Option(None, "--dir", help="The backups folder to check (default: STEWARD_BACKUP_DIR, else <data dir>/backups)"),
    max_age_hours: int = typer.Option(restore_check.MAX_AGE_HOURS, "--max-age-hours", min=1,
                                      help="Fail when the newest backup is older"),
):
    """Prove last night's backup restores: every copy opens with its key, is whole, current and not empty, and every
    uploaded file decrypts. Exit 0 when it all passed, 1 when anything failed. The live books are opened only to
    count their transactions: no migrations or backfills run, so the check never writes to them."""
    s = _settings()
    books = _books(s, prepare=False)
    try:
        result = restore_check.restore_check(books, (dir if dir is not None else s.backups_dir).resolve(),
                                             max_age_hours=max_age_hours)
    finally:
        books.dispose()
    for line in result.lines:
        typer.echo(line)
    raise typer.Exit(0 if result.ok else 1)


@app.command("restore-from-export")
def restore_from_export(file: Path,
                        name: str = typer.Option(None, "--name", help="The new book's name (default: \"{old name} (restored)\")"),
                        manager: list[str] = typer.Option(..., "--manager", help="Username of a manager of the new book (repeat)")):
    """Make a new book from an encrypted backup made in Settings, Export. Asks for its passphrase at a prompt. Never
    overwrites a book: the new one has a new id and a key from this NAS's steward.key."""
    import getpass

    from steward.deps import now
    from steward.services import book_restore
    books = _books(_settings())
    try:
        with Session(books.directory) as ddb:
            ids = []
            for username in manager:
                u = users.find_user(ddb, username)
                if u is None:
                    typer.echo(f"No user {username}.")
                    raise typer.Exit(1)
                ids.append(u.id)
        passphrase = getpass.getpass("Passphrase for this backup: ")
        try:
            info, counts = book_restore.restore(books, file.resolve(), passphrase, name, ids, now())
        except book_restore.RestoreRefused as e:
            typer.echo(e.message)
            raise typer.Exit(1)
        finally:
            passphrase = None
    finally:
        books.dispose()
    typer.echo(f"Restored book {info.slug}: {counts['transactions']:,} transactions, {counts['files']:,} files")


@app.command()
def sync(book: str = typer.Option(None, "--book", help="Only this book (default: every book with a link)")):
    """Pull the latest accounts and transactions from SimpleFIN now."""
    import httpx2
    from steward.books.jobs import sync_all_books
    from steward.deps import now
    from steward.services.categorizer_client import client_for
    s = _settings()
    books = _books(s)
    model = client_for(s)
    try:
        with httpx2.Client(timeout=60) as http:
            results = sync_all_books(books, http, model, now(), s.simplefin_allowed_hosts, only=book)
    finally:
        model.close()
        books.dispose()
    if book is not None and not results:
        typer.echo(f"No book {book}.")
        raise typer.Exit(1)
    if results and all(r == "not linked" for r in results.values()):
        typer.echo("SimpleFIN isn't linked yet.")
        raise typer.Exit(1)
    failed = False
    for slug, res in results.items():
        if isinstance(res, str):
            typer.echo(f"{slug}: {res}")
            failed = failed or res == "failed" or (book is not None and res == "not linked")
            continue
        typer.echo(f"{slug}: {res.institutions_ok} ok, {res.institutions_failed} failed, {res.accounts_new} new "
                   f"accounts, {res.transactions_new} new transactions")
        for e in res.errors:
            typer.echo(f"{slug}: {e}")
        failed = failed or bool(res.errors and res.institutions_ok == 0)
    if failed:
        raise typer.Exit(1)


@app.command("same-accounts")
def same_accounts(check: bool = typer.Option(False, "--check",
                                             help="Look again for accounts already in each household book that look "
                                                  "like the same account")):
    """Accounts that look like one account under two logins: the questions open in each household book, or with
    --check, look again for pairs already in the book (they go on Home)."""
    from steward.deps import now
    from steward.services.same_account.apart import check_book
    from steward.services.same_account.questions import open_count
    books = _books(_settings())
    try:
        for b in books.books():
            if b.kind != "household" or b.id in books.unavailable:
                continue
            with Session(books.engine_for(b)) as db:
                if check:
                    n = check_book(db, now())
                    db.commit()
                    line = (f"{b.slug}: nothing looks like the same account." if n == 0 else
                            f"{b.slug}: 1 pair looks like the same account. It's on Home." if n == 1 else
                            f"{b.slug}: {n} pairs look like the same account. They're on Home.")
                else:
                    n = open_count(db)
                    line = (f"{b.slug}: no questions open." if n == 0 else
                            f"{b.slug}: 1 question open." if n == 1 else f"{b.slug}: {n} questions open.")
            typer.echo(line)
    finally:
        books.dispose()


book_app = typer.Typer(no_args_is_help=True, help="Books: one family's finances each")
app.add_typer(book_app, name="book")


@book_app.command("create")
def book_create(name: str,
                kind: str = typer.Option("parent", "--kind", help="household or parent"),
                owner: list[str] = typer.Option(None, "--owner", help="An owner name, for a parent book (repeat)"),
                manager: list[str] = typer.Option(..., "--manager", help="Username of a first manager (repeat)")):
    """Make a book, for when nobody can sign in to do it from Settings, Books."""
    books = _books(_settings())
    try:
        with Session(books.directory) as ddb:
            ids = []
            for username in manager:
                u = users.find_user(ddb, username)
                if u is None:
                    typer.echo(f"No user {username}.")
                    raise typer.Exit(1)
                ids.append(u.id)
            try:
                info = create_book(books, ddb, name=name, kind=kind, owner_labels=list(owner or []), managers=ids,
                                   allow_household=True)   # only while none exists
            except BookRefused as e:
                typer.echo(str(e))
                raise typer.Exit(1)
    finally:
        books.dispose()
    typer.echo(f"Created book {info.slug} ({info.name})")


@book_app.command("list")
def book_list():
    """Every book: slug, kind and name, and why it can't be opened if it can't."""
    books = _books(_settings())
    try:
        for b in books.books(include_samples=True):
            line = f"{b.slug}\t{b.kind}\t{b.name}"
            if b.id in books.unavailable:
                line += f"\tcan't be opened: {books.unavailable[b.id]}"
            typer.echo(line)
    finally:
        books.dispose()


@book_app.command("people")
def book_people(slug: str = typer.Argument("ours", help="The book's slug"),
                as_json: bool = typer.Option(False, "--json", help="One line of JSON for a program to read.")):
    """Who is in a book, oldest first, and who a household calls Person 1 and Person 2. Changes nothing."""
    from steward.books.people import household_people
    books = _books(_settings(), prepare=False)
    try:
        info = books.book(slug)
        if info is None:
            typer.echo(f"No book {slug}.")
            raise typer.Exit(1)
        people = books.people(info.id)
    finally:
        books.dispose()
    first, second = household_people(people) if info.kind == "household" else (None, None)
    rows = []
    for p in sorted(people, key=lambda p: p.id):
        tag = "Person 1" if p == first else "Person 2" if p == second else "member"
        if as_json:
            rows.append({"username": p.username, "display_name": p.display_name, "role": p.role, "person": tag})
            continue
        typer.echo(f"{tag}\t{p.display_name}\t{p.username}\t{p.role}\tid {p.id}")
    if as_json:
        typer.echo(json.dumps(rows))


@app.command()
def bench(runs: int = typer.Option(5, min=1, help="Timed solves to run"),
          histories: int = typer.Option(2000, help="Simulated histories per solve (the plan uses 2,000)")):
    """Time the retirement engine on this machine against its budgets. Needs no database."""
    from steward.engine.bench import format_bench, run_bench
    res = run_bench(runs=runs, histories=histories)
    typer.echo(format_bench(res))
    if not res.within_budget:
        raise typer.Exit(1)
@app.command()
def ask(question: str,
        book: str = typer.Option(..., "--book", help="The book to ask about"),
        as_: str = typer.Option(..., "--as", help="Username of the member asking"),
        conversation: int = typer.Option(None, "--conversation", help="Continue this conversation")):
    """Ask Claude about a book through the gateway, as a member (ruling 15)."""
    from steward import deps
    from steward.advisor import gateway as gw_mod
    from steward.advisor.state import money
    from steward.advisor.turn import AskEnv, ChatRefused, is_member, run_turn, start_turn
    from steward.books.registry import household_name
    from steward.books.sample_guard import SAMPLE_REFUSED, SampleRefused
    from steward.inventory.present import size_label
    from steward_boundary.protocol import LINES
    s = _settings()
    books = _books(s)
    client = None
    try:
        info = books.book(book)
        if info is None:
            typer.echo(f"No book {book}.")
            raise typer.Exit(1)
        with Session(books.directory) as ddb:
            u = users.find_user(ddb, as_)
        if u is None or not is_member(books.directory, info.id, u.id):
            typer.echo(f"{as_} isn't a member of {book}.")
            raise typer.Exit(1)
        client = gw_mod.client_from_settings(s)
        if client is None:
            typer.echo(f"{gateway_name.fill(LINES['not_set_up'])} Run steward advisor pair first.")
            raise typer.Exit(1)
        with Session(books.directory) as ddb:
            household = household_name(ddb)
        try:
            env = AskEnv(bind=books.engine_for(info).execution_options(immediate=True), directory=books.directory,
                         book=info, user_id=u.id, people=lambda: books.people(info.id),
                         plan_cache=books.plan_cache(info.id), gateway=client, now=deps.now, today=deps.today,
                         household_name=household)
        except SampleRefused:
            typer.echo(SAMPLE_REFUSED)
            raise typer.Exit(1)
        try:
            prep = start_turn(env, question, conversation)
        except ChatRefused as e:
            typer.echo(e.message)
            raise typer.Exit(1)
        final = None
        for event in run_turn(env, prep):
            if event["type"] == "conversation" and event["note"]:
                typer.echo(event["note"], err=True)
            elif event["type"] == "redacted":
                typer.echo(f"Will send: {event['text']}", err=True)
            elif event["type"] == "status":
                typer.echo(f"… {event['text']}", err=True)
            elif event["type"] == "done":
                final = event
        if final["answer"]:
            typer.echo(final["answer"])
        for line in (final["line"], final["long_line"]):
            if line:
                typer.echo(line)
        typer.echo(f"Sent: {final['parts']} parts, {size_label(final['bytes'])} · cost {money(final['cost_cents'])} "
                   f"· conversation {final['conversation_id']}", err=True)
        if final["stop"] not in ("end_turn", "max_tokens"):
            raise typer.Exit(1)
    finally:
        if client is not None:
            client.close()
        books.dispose()


advisor_app = typer.Typer(no_args_is_help=True, help="Chat's link to the gateway")
app.add_typer(advisor_app, name="advisor")


@advisor_app.command("pair")
def advisor_pair(gateway: str = typer.Option(None, "--gateway", help="The gateway's address, if STEWARD_GATEWAY_URL isn't set")):
    """Pair with the gateway: prints a code to give to `steward-gateway pair` on the gateway's machine, then waits for it."""
    import httpx2
    from steward.advisor.gateway import new_code, pair
    s = _settings()
    url = gateway or s.gateway_url
    if not url:
        typer.echo(gateway_name.fill("Set STEWARD_GATEWAY_URL ({gateway}'s Tailscale address, for example "
                                     "http://100.x.y.z:8430) or pass --gateway."))
        raise typer.Exit(1)
    code = new_code()
    typer.echo(gateway_name.fill(f"On {{gateway}}, within 10 minutes, run:\n\n    steward-gateway pair {code}\n\nWaiting…"))
    with httpx2.Client(timeout=5) as http:
        result = pair(s.advisor_token_path, url, code, http=http)
    if result != "paired":
        typer.echo("The gateway refused the code." if result == "refused" else "Nothing answered in 10 minutes.")
        raise typer.Exit(1)
    typer.echo("Paired.")
    if s.gateway_url != url:
        typer.echo(f"Add STEWARD_GATEWAY_URL={url} to Steward's settings file and restart Steward.")


@advisor_app.command("check")
def advisor_check():
    """Show whether the gateway answers, and this month's spending."""
    from steward.advisor import gateway as gw_mod
    from steward.advisor.state import budget_lines, gateway_line, gateway_state
    from steward.deps import today
    s = _settings()
    client = gw_mod.client_from_settings(s)
    try:
        h = client.health() if client is not None else None
    except (gw_mod.GatewayUnavailable, gw_mod.GatewayRefused):
        h = None
    finally:
        if client is not None:
            client.close()
    state = gateway_state(h, client is not None)
    typer.echo(gateway_line(state))
    if h and h.get("budget"):
        typer.echo(budget_lines(h["budget"], "the household book", today())["line"])
    if state != "ok":
        raise typer.Exit(1)


@advisor_app.command("log")
def advisor_log(book: str = typer.Option(..., "--book"), limit: int = typer.Option(20, "--limit", min=1, max=50),
                as_json: bool = typer.Option(False, "--json", help="Every row with its exact JSON")):
    """What was sent to Anthropic from a book, newest first (spec 4.6)."""
    import json as _json
    from steward.advisor.outgoing import export, requests_page
    from steward.deps import today
    books = _books(_settings())
    try:
        info = books.book(book)
        if info is None:
            typer.echo(f"No book {book}.")
            raise typer.Exit(1)
        with Session(books.engine_for(info)) as db:
            if as_json:
                typer.echo(_json.dumps(export(db), ensure_ascii=False, indent=2))
                return
            for r in requests_page(db, books.directory, offset=0, today=today())["requests"][:limit]:
                typer.echo(f"{r['when']}\t{r['who']}\t{r['channel']}\t{r['what']}\t{r['size']}")
    finally:
        books.dispose()


machine_check_app = typer.Typer(no_args_is_help=True, help="The machine check (how this computer runs Steward's jobs)")
app.add_typer(machine_check_app, name="machine-check")


@machine_check_app.command("save")
def machine_check_save():
    """Store the machine check the install manager measured. The JSON is read from the STEWARD_MACHINE_CHECK
    environment variable only, never from arguments."""
    import json

    from steward.deps import now
    from steward.services import machine_check as mc
    raw = os.environ.get(mc.ENV)
    try:
        if not raw:
            raise mc.BadCheck(f"There is no machine check to save: {mc.ENV} is not set.")
        if len(raw.encode()) > mc.MAX_BYTES:
            raise mc.BadCheck("The machine check is over 16 KB.")
        try:
            data = mc.validate(json.loads(raw))
        except ValueError as e:
            if isinstance(e, mc.BadCheck):
                raise
            raise mc.BadCheck("The machine check isn't readable JSON.") from None
    except mc.BadCheck as e:
        typer.echo(str(e))
        raise typer.Exit(1)
    books = _books(_settings(), prepare=False)
    try:
        with Session(books.directory) as ddb:
            mc.store(ddb, data, now())
    finally:
        books.dispose()
    typer.echo("Machine check saved.")


@machine_check_app.command("time")
def machine_check_time():
    """Time the pages and a plan run on this computer, in a throwaway vault that is removed after. Prints one JSON
    line. It never reads STEWARD_DATA_DIR or opens the books."""
    import json
    import shutil
    import tempfile

    from steward.services import machine_timing as mt
    work = Path(tempfile.mkdtemp(prefix="steward-check-"))
    try:
        out = mt.time_jobs(work)
    except mt.TooSlow:
        typer.echo(f"The check took longer than {mt.WALL_S} seconds.")
        raise typer.Exit(1)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    typer.echo(json.dumps(out))


window_notice_app = typer.Typer(no_args_is_help=True, help="A newer release or a sign-out day, found for Steward by the program that set it up")
app.add_typer(window_notice_app, name="window-notice")


@window_notice_app.command("save")
def window_notice_save():
    """Store what the setup window found: a newer release it verified, and the day phone access signs out. The JSON
    is read from the STEWARD_WINDOW_NOTICE environment variable only, never from arguments, and is never printed."""
    from steward.deps import now
    from steward.services import window_notice as wn
    try:
        notice = wn.parse(os.environ.get(wn.ENV, ""), now())
    except wn.BadNotice:
        typer.echo("The notice couldn't be read.")
        raise typer.Exit(1)
    books = _books(_settings(), prepare=False)
    try:
        with Session(books.directory) as ddb:
            wn.store(ddb, notice)
    finally:
        books.dispose()
    typer.echo("Notice saved.")
