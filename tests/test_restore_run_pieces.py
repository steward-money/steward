"""A backup run is read without following any link (security review of 3c, class A). A run's pieces are the directory
copy, each book's copy (steward.db is ours), a -wal beside one, and each mirrored file. Someone who can write the backup
folder plants a symlink, a hard link, a FIFO or a path out of the folder at one of them; the restore, the check and
the new computer's restore each refuse the run as damaged before anything is written, so no key or other file is ever
read into the books, and from there into the next backup (S2). And the only way restore.py reads a run is _Run."""
import ast
import json
import os
import shutil
import stat as stat_mod
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from steward.auth import setup_link
from steward.books.registry import open_books
from steward.db.keys import ensure_key, read_key
from steward.services import new_pc_restore as npr
from steward.services import restore as rs
from steward.services.new_pc_restore import PENDING_DIR, Refused, arm, finish, pending, status
from tests.new_pc_fixtures import (  # noqa: F401  (fixtures)
    NOW as NEW_NOW, STAMP as NEW_STAMP, old_install, old_key, pending_key_file, pointed, restore_from, tree, usernames,
)
from tests.test_restore import MON, NOW, snapshot, vault  # noqa: F401  (vault is a fixture)

ROOT = Path(__file__).resolve().parents[1]
KINDS = ["directory", "steward.db", "book", "wal", "file"]
HOWS = ["symlink", "hardlink", "fifo", "escape"]
# A hard link is a snapshot tool's copy (rsnapshot, rsync --link-dest, Back In Time, Time Machine on HFS+): refused
# with its own code and a way on. Anything else that isn't a plain copy is damaged.
CODE = {how: "linked" if how == "hardlink" else "damaged" for how in HOWS}
DAMAGED_LINE = "Backup {stamp} holds a link or a file that isn't a plain copy, so it can't be restored."
LINKED_LINE = ("Backup {stamp} holds linked files, and Steward reads only plain copies. Nothing changed. Copy the "
               "folder somewhere as plain files, then choose the copy with --dir.")
LINE = {how: LINKED_LINE if how == "hardlink" else DAMAGED_LINE for how in HOWS}


def piece_name(kind: str, stamp: str) -> str:
    return {"directory": f"steward-directory-{stamp}.db", "steward.db": f"steward-ours-{stamp}.db",
            "book": f"steward-kit-{stamp}.db", "wal": f"steward-kit-{stamp}.db-wal",
            "file": "steward-kit-files/1"}[kind]


def plant(folder: Path, kind: str, how: str, stamp: str, secret: Path, outside: Path) -> None:
    """One piece of the run in `folder` made a link, a hard link to `secret`, a FIFO, or a path out of the folder (the
    real piece moved to `outside` and reached through a link: for a file, its mirror folder is the link)."""
    p = folder / piece_name(kind, stamp)
    if kind == "wal" and how in ("fifo", "symlink", "hardlink"):
        p.unlink(missing_ok=True)
    if how == "symlink":
        p.unlink(missing_ok=True)
        os.symlink(secret, p)
    elif how == "hardlink":
        p.unlink(missing_ok=True)
        os.link(secret, p)
    elif how == "fifo":
        p.unlink(missing_ok=True)
        os.mkfifo(p)
    elif kind == "file":
        mirror = p.parent
        shutil.move(mirror, outside / mirror.name)
        os.symlink(outside / mirror.name, mirror)
    else:
        moved = outside / p.name
        if p.exists():
            shutil.move(p, moved)
        else:
            moved.write_bytes(b"a -wal from somewhere else")
        os.symlink(os.path.relpath(moved, p.parent), p)


def led_to(how: str, secret: Path, outside: Path) -> Path:
    """What the planted piece leads to: `secret`, but for a hard link another snapshot's copy of the piece, which is
    what a snapshot tool leaves and what `linked` is for. A hard link to the key file itself, or to a live database,
    is told by what it is and is damaged (test_a_piece_that_is_the_installs_key_or_a_live_database_is_refused)."""
    if how != "hardlink":
        return secret
    other = outside / "another-snapshots-copy"
    other.write_bytes(b"the same piece, in the snapshot before")
    return other


def no_writes(monkeypatch):
    """Anything a restore or a check writes in the data folder fails the test."""
    for name in ("_mkdir", "_write_json", "_clear_leftovers"):
        monkeypatch.setattr(rs, name, lambda *a, **k: pytest.fail("written before the run was refused"))
    monkeypatch.setattr(rs.tempfile, "mkdtemp", lambda *a, **k: pytest.fail("a check folder before the refusal"))


@pytest.mark.parametrize("how", HOWS)
@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("what", ["restore", "check"])
def test_a_link_or_a_special_file_in_a_run_is_refused_before_anything_is_written(vault, tmp_path_factory, monkeypatch,  # noqa: F811
                                                                                 what, kind, how):
    vault.run(MON)
    vault.close()
    outside = tmp_path_factory.mktemp("outside")
    plant(vault.backups, kind, how, MON, led_to(how, vault.settings.key_path, outside), outside)
    before = snapshot(vault.data)
    master = vault.master
    no_writes(monkeypatch)
    with pytest.raises(rs.RestoreRefused) as e:
        if what == "restore":
            rs.restore(vault.settings, rs.Source("stamp", MON), master=master, now=NOW)
        else:
            rs.check(vault.settings, rs.Source("stamp", MON), master=master)
    assert (e.value.code, e.value.message) == (CODE[how], LINE[how].format(stamp=MON))
    assert master not in e.value.message
    assert snapshot(vault.data) == before


@pytest.fixture
def fresh(pointed):  # noqa: F811
    ensure_key(pointed.key_path)
    books = open_books(pointed)
    try:
        with Session(books.directory) as ddb:
            setup_link.issue(ddb, NEW_NOW)
    finally:
        books.dispose()
    return pointed


@pytest.mark.parametrize("how", HOWS)
@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("when", ["arm", "finish"])
def test_a_new_computers_restore_refuses_such_a_run_and_leaves_the_fresh_install_empty(
        fresh, old_install, old_key, tmp_path_factory, monkeypatch, when, kind, how):  # noqa: F811
    """The review's sequence: the mirrored file 1 made a link to the pending key, which dangles at arm and is there at
    finish. Planted before arm, arm refuses; planted after it, finish refuses, and the pending key goes."""
    outside = tmp_path_factory.mktemp("outside")
    fresh_key = fresh.key_path.read_bytes()
    secret = pending_key_file(fresh) if how == "symlink" else led_to(how, fresh.key_path, outside)
    if when == "finish":
        arm(fresh, old_key, None, NEW_NOW)
    plant(old_install.backups_dir, kind, how, NEW_STAMP, secret, outside)
    before = tree(fresh.data_dir, skip=(PENDING_DIR,))
    if when == "arm":
        monkeypatch.setattr(rs.tempfile, "mkdtemp", lambda *a, **k: pytest.fail("a check folder before the refusal"))
        with pytest.raises(Refused) as e:
            arm(fresh, old_key, None, NEW_NOW)
        assert (e.value.code, e.value.message) == (CODE[how], npr.WORDS[CODE[how]])
        assert not (fresh.data_dir / PENDING_DIR).exists()
    else:
        assert finish(fresh, NEW_NOW, has_people=lambda: False) == "failed"
        assert status(fresh) == {"state": "failed", "refused": CODE[how], "stamp": NEW_STAMP, "without": None}
    assert tree(fresh.data_dir, skip=(PENDING_DIR,)) == before
    assert fresh.key_path.read_bytes() == fresh_key and usernames(fresh) == []
    assert not pending(fresh) and not pending_key_file(fresh).exists()
    keys = (read_key(fresh.key_path).encode(), old_key.encode())
    for p in fresh.data_dir.rglob("*"):
        if p.is_file() and not p.is_symlink() and p != fresh.key_path:
            assert not any(k in p.read_bytes() for k in keys), p


# -- the guard: restore.py reads a run only through _Run ---------------------------------------------------------------

# Calls that follow a link or read a path by its name. Inside _Run none of them is used; os.open and os.stat are,
# with O_NOFOLLOW and follow_symlinks=False.
FOLLOWING = {"is_file", "is_dir", "exists", "iterdir", "copyfile", "copy", "copy2", "copytree", "read_bytes",
             "read_text", "resolve", "glob", "rglob", "walk", "scandir", "lstat", "samefile", "open_text"}


def _names_in(node: ast.AST) -> set[str]:
    return {n.attr if isinstance(n, ast.Attribute) else n.id
            for n in ast.walk(node) if isinstance(n, (ast.Attribute, ast.Name))}


def test_restore_reads_a_run_only_through_one_helper():
    tree = ast.parse((ROOT / "src/steward/services/restore.py").read_text())
    helper = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "_Run")
    inside = {id(n) for n in ast.walk(helper)}
    # Where the run's folder comes from (the backup folder setting, and the list of runs in it): only inside _Run.
    reaching = [n for n in ast.walk(tree) if id(n) not in inside
                and ((isinstance(n, ast.Attribute) and n.attr in ("backups_dir", "backup_dir"))
                     or (isinstance(n, ast.Name) and n.id == "list_runs" and isinstance(n.ctx, ast.Load))
                     or (isinstance(n, ast.Attribute) and n.attr.startswith(("_Run__", "__"))
                         and not n.attr.endswith("__")))]
    assert reaching == [], [f"restore.py:{n.lineno}" for n in reaching]
    calls = [n for n in ast.walk(helper) if isinstance(n, ast.Call)]
    methods = {c.func.attr if isinstance(c.func, ast.Attribute) else getattr(c.func, "id", "") for c in calls}
    assert methods & FOLLOWING == set(), methods & FOLLOWING
    assert "open" not in {c.func.id for c in calls if isinstance(c.func, ast.Name)}
    opens = [c for c in calls if isinstance(c.func, ast.Attribute) and c.func.attr == "open"
             and isinstance(c.func.value, ast.Name) and c.func.value.id == "os"]
    stats = [c for c in calls if isinstance(c.func, ast.Attribute) and c.func.attr == "stat"]
    assert opens and stats, "the helper opens and checks the pieces itself"
    for c in opens:
        if "O_NOFOLLOW" not in _names_in(c):
            # Only the run's folder itself is opened as named: it may be a mount or a link the person chose.
            assert any(isinstance(a, ast.Attribute) and a.attr == "__folder" for a in ast.walk(c.args[0])), c.lineno
    for c in stats:
        assert any(k.arg == "follow_symlinks" and isinstance(k.value, ast.Constant) and k.value.value is False
                   for k in c.keywords) or (isinstance(c.func.value, ast.Name) and c.func.value.id == "os"
                                            and c.func.attr == "fstat"), c.lineno
    # Every function in restore.py that copies or sizes a stamp's pieces does it through _Run's own methods.
    own = {f.name for f in helper.body if isinstance(f, ast.FunctionDef)}
    assert {"scan", "has", "copy", "size"} <= own
    used = {n.attr for n in ast.walk(tree) if id(n) not in inside and isinstance(n, ast.Attribute)
            and isinstance(n.value, ast.Name) and n.value.id == "run"}
    assert used and used <= own, used - own


def test_new_pc_restore_reads_the_folder_only_through_restore():
    """new_pc_restore lists the runs' names and hands the folder to restore; it opens nothing in it itself."""
    tree = ast.parse((ROOT / "src/steward/services/new_pc_restore.py").read_text())
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in FOLLOWING - {"is_dir"}:
            assert "restore_from" not in _names_in(n), f"new_pc_restore.py:{n.lineno}"
    assert npr.runs.__doc__


@pytest.mark.parametrize("how", HOWS)
@pytest.mark.parametrize("kind", KINDS)
def test_the_nightly_check_reports_such_a_run_damaged_and_copies_nothing(vault, tmp_path_factory, monkeypatch,  # noqa: F811
                                                                         kind, how):
    """restore-check copies a run's pieces into its scratch folder to open them: a link there (to the key, say) would
    be read and opened. The run is reported damaged, and nothing is copied, opened or decrypted."""
    from datetime import datetime

    from steward.services import restore_check as rc
    vault.run(MON)
    vault.close()
    outside = tmp_path_factory.mktemp("outside")
    plant(vault.backups, kind, how, MON, led_to(how, vault.settings.key_path, outside), outside)
    read = []
    monkeypatch.setattr(rs, "_write_from", lambda fd, dst: read.append(dst))
    monkeypatch.setattr(rc.shutil, "copyfile", lambda src, dst: read.append(src))
    monkeypatch.setattr(rc, "make_engine", lambda path, key: read.append(path))
    monkeypatch.setattr(rc.FileStore, "read", lambda self, fid: read.append(fid))
    try:
        r = rc.restore_check(vault.books, vault.backups, now=datetime(2026, 11, 16, 9, 0))
    finally:
        vault.close()
    assert not r.ok and r.failures == 1 and r.books == 0
    assert r.lines == [LINE[how].format(stamp=MON)]
    assert read == []
    assert vault.master not in "\n".join(r.lines)


def test_the_nightly_check_still_passes_a_plain_run(vault):  # noqa: F811
    from datetime import datetime

    from steward.services import restore_check as rc
    vault.run(MON)
    vault.close()
    try:
        r = rc.restore_check(vault.books, vault.backups, now=datetime(2026, 11, 16, 9, 0))
    finally:
        vault.close()
    assert r.ok and r.books == 2 and r.files == 2, r.lines


def _names_counted_as(monkeypatch, n: int) -> None:
    """Every piece _Run looks at reports `n` names: 0 is what Docker Desktop's shares, SMB and FUSE may say."""
    import types
    real_stat, real_fstat = os.stat, os.fstat

    def told(st):
        return types.SimpleNamespace(**{**{k: getattr(st, k) for k in dir(st) if k.startswith("st_")}, "st_nlink": n}) \
            if stat_mod.S_ISREG(st.st_mode) else st

    monkeypatch.setattr(rs.os, "stat", lambda p, *a, **k: told(real_stat(p, *a, **k)) if k.get("dir_fd") is not None
                        else real_stat(p, *a, **k))
    monkeypatch.setattr(rs.os, "fstat", lambda fd: told(real_fstat(fd)))


@pytest.mark.parametrize("n", [0, 1, 2])
@pytest.mark.parametrize("what", ["restore", "check"])
def test_a_link_count_of_more_than_one_is_refused_and_an_unknown_one_is_not(vault, monkeypatch, what, n):  # noqa: F811
    vault.run(MON)
    vault.close()
    master = vault.master
    _names_counted_as(monkeypatch, n)
    go = (lambda: rs.restore(vault.settings, rs.Source("stamp", MON), master=master, now=NOW)) if what == "restore" \
        else (lambda: rs.check(vault.settings, rs.Source("stamp", MON), master=master))
    if n == 2:
        before = snapshot(vault.data)
        with pytest.raises(rs.RestoreRefused) as e:
            go()
        assert (e.value.code, e.value.message) == ("linked", LINKED_LINE.format(stamp=MON))
        assert snapshot(vault.data) == before
    else:
        r = go()
        assert (r.books if what == "restore" else r) == 2


OWN = {"key": "steward.key", "directory": "directory.db", "ours": "steward.db", "book": "books/kit/book.db"}


@pytest.mark.parametrize("counted", [0, None])
@pytest.mark.parametrize("own", sorted(OWN))
@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("what", ["restore", "check"])
def test_a_piece_that_is_the_installs_key_or_a_live_database_is_refused(vault, tmp_path_factory, monkeypatch, what,  # noqa: F811
                                                                        kind, own, counted):
    """Where the folder's file system reports a link count of 0, a second name can't be told from the count. A piece
    that is the key file or a live database under another name is told by its device and inode, and the run is
    refused as damaged before anything is written (private #219). The same where names are counted: it is never
    called linked, whose way on is to copy the folder as plain files."""
    vault.run(MON)
    vault.close()
    secret = vault.data / OWN[own]
    assert secret.is_file()
    plant(vault.backups, kind, "hardlink", MON, secret, tmp_path_factory.mktemp("outside"))
    if counted is not None:
        _names_counted_as(monkeypatch, counted)
    before = snapshot(vault.data)
    master = vault.master
    no_writes(monkeypatch)
    with pytest.raises(rs.RestoreRefused) as e:
        if what == "restore":
            rs.restore(vault.settings, rs.Source("stamp", MON), master=master, now=NOW)
        else:
            rs.check(vault.settings, rs.Source("stamp", MON), master=master)
    assert (e.value.code, e.value.message) == ("damaged", DAMAGED_LINE.format(stamp=MON))
    assert snapshot(vault.data) == before


@pytest.mark.parametrize("own", sorted(OWN))
def test_the_nightly_check_refuses_such_a_piece_too(vault, tmp_path_factory, monkeypatch, own):  # noqa: F811
    from datetime import datetime

    from steward.services import restore_check as rc
    vault.run(MON)
    vault.close()
    plant(vault.backups, "file", "hardlink", MON, vault.data / OWN[own], tmp_path_factory.mktemp("outside"))
    _names_counted_as(monkeypatch, 0)
    read = []
    monkeypatch.setattr(rs, "_write_from", lambda fd, dst: read.append(dst))
    try:
        r = rc.restore_check(vault.books, vault.backups, now=datetime(2026, 11, 16, 9, 0))
    finally:
        vault.close()
    assert not r.ok and r.lines == [DAMAGED_LINE.format(stamp=MON)] and read == []


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("when", ["arm", "finish"])
def test_a_new_computers_restore_refuses_a_piece_that_is_the_fresh_installs_key(fresh, old_install, old_key,  # noqa: F811
                                                                               tmp_path_factory, when, kind):
    fresh_key = fresh.key_path.read_bytes()
    if when == "finish":
        arm(fresh, old_key, None, NEW_NOW)
    plant(old_install.backups_dir, kind, "hardlink", NEW_STAMP, fresh.key_path, tmp_path_factory.mktemp("outside"))
    before = tree(fresh.data_dir, skip=(PENDING_DIR,))
    if when == "arm":
        with pytest.raises(Refused) as e:
            arm(fresh, old_key, None, NEW_NOW)
        assert (e.value.code, e.value.message) == ("damaged", npr.WORDS["damaged"])
        assert not (fresh.data_dir / PENDING_DIR).exists()
    else:
        assert finish(fresh, NEW_NOW, has_people=lambda: False) == "failed"
        assert status(fresh) == {"state": "failed", "refused": "damaged", "stamp": NEW_STAMP, "without": None}
    assert tree(fresh.data_dir, skip=(PENDING_DIR,)) == before
    assert fresh.key_path.read_bytes() == fresh_key and usernames(fresh) == [] and not pending(fresh)


@pytest.mark.parametrize("kind", KINDS)
def test_a_new_computers_restore_refuses_a_piece_that_is_the_pending_spare_key(fresh, old_install, old_key,  # noqa: F811
                                                                             tmp_path_factory, monkeypatch, kind):
    """The spare key waiting in .new-pc-restore is this install's too: on a file system that reports a link count of
    0, a second name for it planted in the run between arm and the next start is told by device and inode, so the
    spare key is never copied into the books (and so never into the next backup)."""
    arm(fresh, old_key, None, NEW_NOW)
    waiting = fresh.data_dir / PENDING_DIR / npr.KEY
    assert waiting.is_file()
    plant(old_install.backups_dir, kind, "hardlink", NEW_STAMP, waiting, tmp_path_factory.mktemp("outside"))
    _names_counted_as(monkeypatch, 0)
    assert finish(fresh, NEW_NOW, has_people=lambda: False) == "failed"
    assert status(fresh)["refused"] == "damaged"
    secret = old_key.encode() if isinstance(old_key, str) else old_key
    for path in (fresh.data_dir / "books").rglob("*"):
        assert not path.is_file() or secret not in path.read_bytes(), path


def test_the_pending_key_path_is_new_pc_restores():
    assert rs.PENDING_KEY == f"{npr.PENDING_DIR}/{npr.KEY}"


def test_a_copy_refuses_a_piece_swapped_for_the_key_after_the_scan(vault, tmp_path, monkeypatch):  # noqa: F811
    """copy() takes only the file scan() saw; one that became the key file since is refused by what it is, too."""
    vault.run(MON)
    vault.close()
    run = rs._Run(vault.settings, rs.Source("stamp", MON))
    run.scan()
    name = piece_name("file", MON)
    seen = run._Run__seen[name]
    (vault.backups / name).unlink()
    os.link(vault.settings.key_path, vault.backups / name)
    st = os.stat(vault.backups / name)
    run._Run__seen[name] = (st.st_dev, st.st_ino, seen[2])       # as if scan() had been fooled
    _names_counted_as(monkeypatch, 0)
    with pytest.raises(rs.RestoreRefused) as e:
        run.copy(name, tmp_path / "out")
    assert e.value.code == "damaged" and not (tmp_path / "out").exists()


def test_linked_has_its_own_sentence_everywhere():
    """The new computer's sentence, the window's copy of it, and the setup page's, word for word; the CLI and the
    nightly check say restore's own line (above)."""
    assert npr.WORDS["linked"] == ("This backup holds linked files, and Steward reads only plain copies. Nothing "
                                   "changed. Copy the folder somewhere as plain files, then choose the copy.")
    assert "linked" in npr.Code.__args__ and "linked" in rs.Code.__args__
    for ts in ("web/src/manager/copy.ts", "web/src/screens/setup/copy.ts"):
        text = (ROOT / ts).read_text()
        assert f"  linked: '{npr.WORDS['linked']}'," in text, ts


def test_the_cli_says_linked_for_restore_and_its_check(vault):  # noqa: F811
    from typer.testing import CliRunner

    from steward.cli import app
    vault.run(MON)
    vault.close()
    p = vault.backups / piece_name("book", MON)
    os.link(p, vault.backups.parent / "second-name.db")
    for argv in (["restore", "--check"], ["restore"]):
        r = CliRunner().invoke(app, argv)
        assert (r.exit_code, r.output) == (1, LINKED_LINE.format(stamp=MON) + "\n"), argv
    r = CliRunner().invoke(app, ["restore", "--check", "--json"])
    assert json.loads(r.output) == {"refused": "linked", "message": LINKED_LINE.format(stamp=MON)}


# -- the guard: no other module reads a run's pieces itself -------------------------------------------------------------

# The folders a backup run is read from, by every name Steward's code (src/, the manager included) gives them: the
# install's backup folder (the setting and its folder), the restore folder another computer's runs are read from, and
# the manager's names for either.
FOLDERS = {"backups_dir", "backup_dir", "restore_from", "backup_folder", "backups_folder", "restore_folder"}
# Calls that read a file's bytes by its name (or open it to be read), following any link there.
READS = {"copyfile", "copy", "copy2", "copytree", "copyfileobj", "move", "read_bytes", "read_text", "open", "fdopen",
         "make_engine", "create_engine", "connect", "FileStore", "cmp", "file_digest", "ZipFile", "make_archive",
         # Another program handed the path (cp, tar, cat) reads it too. run and call count only as subprocess's own.
         "subprocess.run", "subprocess.call", "check_call", "check_output", "Popen", "getoutput", "getstatusoutput",
         "system", "popen"}
QUALIFIED = {"subprocess": {"run", "call"}}     # names too plain to count by themselves: counted with their module
# A call's answer holds a backup folder (or a path under one) when anything it is given, or called on, does: sorted(),
# max(), os.path.join() and the rest pass a path through. These are the calls whose answer is never a path:
NOT_PATH = {
    "len", "bool",          # a count, a yes or no
    "_Run", "run_in",       # a run, read only through _Run's own methods (checked below)
    "list_runs",            # the runs' stamps and counts, read from names only
    "listdir",              # bare names: one is a path under the folder only joined to it, and the join names the folder
}
# Likewise a path's own name is a bare name, not a path under its folder.
NAMES = {"name", "stem", "suffix"}


def _called(c: ast.Call) -> str:
    return c.func.attr if isinstance(c.func, ast.Attribute) else getattr(c.func, "id", "")


def _targets(node: ast.AST) -> list[str]:
    return [n.id for n in ast.walk(node) if isinstance(n, ast.Name)]


def _walk(fn: ast.AST) -> Iterator[ast.AST]:
    """Every node of a function, or, for a module, of the code that runs when it is imported: its own statements and
    its classes' bodies, never a function's (each is looked at by itself) or restore's _Run."""
    if not isinstance(fn, ast.Module):
        yield from ast.walk(fn)
        return
    todo = list(fn.body)
    while todo:
        n = todo.pop()
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) or (isinstance(n, ast.ClassDef) and n.name == "_Run"):
            continue
        yield n
        todo.extend(ast.iter_child_nodes(n))


def _stored(node: ast.AST) -> list[ast.AST]:
    """What an assignment binds: its targets."""
    if isinstance(node, ast.Assign):
        return node.targets
    return [node.target] if isinstance(node, (ast.AnnAssign, ast.AugAssign, ast.NamedExpr)) else []


def _named_lambdas(module: ast.Module) -> list[ast.FunctionDef]:
    """`name = lambda ...: ...` anywhere in the module, as the function it is: its parameters, and its one answer."""
    out = []
    for n in ast.walk(module):
        if isinstance(n, ast.Assign) and isinstance(n.value, ast.Lambda):
            for t in n.targets:
                if isinstance(t, ast.Name):
                    out.append(ast.FunctionDef(name=t.id, args=n.value.args, body=[ast.Return(value=n.value.body)],
                                               decorator_list=[], type_params=[], lineno=n.lineno, col_offset=0))
    return out


def _params(fn) -> list[str]:
    a = fn.args
    return [p.arg for p in [*a.posonlyargs, *a.args, *([a.vararg] if a.vararg else []), *a.kwonlyargs,
                            *([a.kwarg] if a.kwarg else [])]]


def _given(c: ast.Call, which: set[str] | None, names: list[str]) -> list[ast.AST]:
    """What a call is given: everything, and what it is called on; or, for a function of the module whose parameters
    are `names` (in order), only what lands on the parameters in `which`."""
    on = [c.func.value] if isinstance(c.func, ast.Attribute) else []
    if which is None:
        return [*on, *c.args, *(k.value for k in c.keywords)]
    pos = names[1:] if names[:1] in (["self"], ["cls"]) and on else names
    out = [a for i, a in enumerate(c.args) if isinstance(a, ast.Starred) or (i < len(pos) and pos[i] in which)]
    return out + [k.value for k in c.keywords if k.arg is None or k.arg in which]


class _Module:
    """One module's functions (outside restore's _Run), and for each: the parameters whose path it reads (`reads`)
    and the parameters whose path its answer holds (`passes`), both found from the source to a fixpoint."""

    def __init__(self, module: ast.Module):
        helper = next((n for n in module.body if isinstance(n, ast.ClassDef) and n.name == "_Run"), None)
        inside = {id(n) for n in ast.walk(helper)} if helper is not None else set()
        self.fns = [f for f in ast.walk(module) if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and id(f) not in inside] + [f for f in _named_lambdas(module) if id(f.args) not in inside]
        self.top = module               # the code that runs at import, looked at as one more function (_walk)
        self.names = {f.name: _params(f) for f in self.fns}
        # What an import calls a thing here: `from shutil import copyfile as cp` makes cp copyfile, and `import
        # subprocess as sp` makes sp subprocess.
        self.aliases: dict[str, str] = {}
        self.modules: dict[str, str] = {}
        for n in ast.walk(module):
            if isinstance(n, ast.ImportFrom):
                for a in n.names:
                    plain = a.name in QUALIFIED.get(n.module or "", ())
                    self.aliases[a.asname or a.name] = f"{n.module}.{a.name}" if plain else a.name
            elif isinstance(n, ast.Import):
                for a in n.names:
                    self.modules[a.asname or a.name] = a.name
        self.reads: dict[str, set[str]] = {}
        self.passes: dict[str, set[str]] = {}
        # The attributes a path under a backup folder is kept in (`self.where = s.backups_dir`), anywhere in the
        # module: reading `x.where` in another function reads that path.
        self.attrs: set[str] = set()
        while True:
            reads: dict[str, set[str]] = {}
            passes: dict[str, set[str]] = {}
            attrs = {a.attr for f in [*self.fns, self.top] for tainted in [self.flow(f, set())] for n in _walk(f)
                     if _stored(n) and n.value is not None and self.mentions(n.value, tainted)
                     for t in _stored(n) for a in ast.walk(t) if isinstance(a, ast.Attribute)} | self.attrs
            for f in self.fns:
                for p in _params(f):
                    tainted = self.flow(f, {p})
                    if self.reading_calls(f, tainted):
                        reads.setdefault(f.name, set()).add(p)
                    if any(isinstance(n, (ast.Return, ast.Yield, ast.YieldFrom)) and n.value is not None
                           and self.mentions(n.value, tainted) for n in ast.walk(f)):
                        passes.setdefault(f.name, set()).add(p)
            for name in reads.keys() | passes.keys():   # a name defined twice is both, so nothing is dropped
                reads.setdefault(name, set()).update(self.reads.get(name, set()))
                passes.setdefault(name, set()).update(self.passes.get(name, set()))
            if (reads, passes, attrs) == (self.reads, self.passes, self.attrs):
                break
            self.reads, self.passes, self.attrs = reads, passes, attrs

    def called(self, c: ast.Call) -> str:
        """What a call calls, by the name READS and NOT_PATH know it: an imported name by what it was imported as
        (whatever it is called here), and run or call as subprocess's own only on subprocess."""
        f = c.func
        if isinstance(f, ast.Attribute):
            module = self.modules.get(f.value.id) if isinstance(f.value, ast.Name) else None
            return f"{module}.{f.attr}" if f.attr in QUALIFIED.get(module, ()) else f.attr
        name = getattr(f, "id", "")
        return name if name in self.names else self.aliases.get(name, name)

    def mentions(self, node: ast.AST, tainted: set[str]) -> bool:
        """`node` is a backup folder or a path under one: it names one, or a name that holds one, or is the answer of
        a call given one (for a function of the module, at a parameter its answer holds), but for the calls whose
        answer is never a path and a path's own name."""
        if isinstance(node, ast.Call):
            name = self.called(node)
            if name in NOT_PATH:
                return False
            if name in self.names:
                return any(self.mentions(a, tainted)
                           for a in _given(node, self.passes.get(name, set()), self.names[name]))
        if isinstance(node, ast.Attribute) and node.attr in NAMES:
            return False
        if isinstance(node, ast.Lambda):
            return False
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            # A comprehension's answer is its elements: they hold a path when what they are made of does.
            inner = set(tainted)
            for g in node.generators:
                if self.mentions(g.iter, inner):
                    inner |= set(_targets(g.target))
                inner |= {w.target.id for cond in g.ifs for w in ast.walk(cond)
                          if isinstance(w, ast.NamedExpr) and self.mentions(w.value, inner)}
            return any(self.mentions(e, inner) for e in ([node.key, node.value] if isinstance(node, ast.DictComp)
                                                         else [node.elt]))
        if (isinstance(node, ast.Attribute) and (node.attr in FOLDERS or node.attr in self.attrs)) or \
                (isinstance(node, ast.Name) and (node.id in FOLDERS or node.id in tainted)):
            return True
        return any(self.mentions(child, tainted) for child in ast.iter_child_nodes(node))

    def flow(self, fn: ast.AST, seeds: set[str]) -> set[str]:
        """The names in `fn` that hold a backup folder or a path under one: `seeds`, and every name assigned (or
        looped, or bound by `with`) from an expression that mentions one, to a fixpoint. A lambda handed to a call
        beside one (map, sorted's key), or called on one where it stands, holds it in its parameters."""
        tainted = set(seeds)
        while True:
            before = len(tainted)
            for n in _walk(fn):
                if isinstance(n, (ast.Assign, ast.AnnAssign, ast.AugAssign, ast.NamedExpr)) and n.value is not None \
                        and self.mentions(n.value, tainted):
                    for t in (n.targets if isinstance(n, ast.Assign) else [n.target]):
                        tainted |= set(_targets(t))
                elif isinstance(n, (ast.For, ast.AsyncFor, ast.comprehension)) and self.mentions(n.iter, tainted):
                    tainted |= set(_targets(n.target))
                elif isinstance(n, ast.withitem) and n.optional_vars is not None \
                        and self.mentions(n.context_expr, tainted):
                    tainted |= set(_targets(n.optional_vars))
                elif isinstance(n, ast.Call):
                    given = [*_given(n, None, []), n.func]
                    lambdas = [a for a in given if isinstance(a, ast.Lambda)]
                    if lambdas and any(self.mentions(a, tainted) for a in given):
                        tainted |= {p for lam in lambdas for p in _params(lam)}
            if len(tainted) == before:
                return tainted

    def reading_calls(self, fn: ast.AST, tainted: set[str]) -> list[ast.Call]:
        """The calls in `fn` that read a file under a backup folder: one of READS given one (or called on one), or a
        function of the module given one at a parameter it reads."""
        out = []
        for c in _walk(fn):
            if not isinstance(c, ast.Call):
                continue
            name, own = self.called(c), _called(c)
            if name in READS:
                given = _given(c, None, [])
            elif own in self.reads:
                given = _given(c, self.reads[own], self.names[own])
            else:
                continue
            if any(self.mentions(a, tainted) for a in given):
                out.append(c)
        return out


def _findings(module: ast.Module, label: str) -> list[str]:
    """Every place in `module`, outside restore's _Run, that reads a file under a backup folder itself, and every use
    of a run taken from restore that isn't one of _Run's own methods."""
    m = _Module(module)
    found = [f"{label}:{c.lineno}" for f in [*m.fns, m.top] for c in m.reading_calls(f, m.flow(f, set()))]
    # A run taken from restore is read only through _Run's own methods.
    if not any(isinstance(n, ast.ClassDef) and n.name == "_Run" for n in module.body):
        own = _run_methods()
        runs = {t for n in ast.walk(module) if isinstance(n, (ast.Assign, ast.NamedExpr)) and
                isinstance(n.value, ast.Call) and m.called(n.value) in {"_Run", "run_in"}
                for t in _targets(n.targets[0] if isinstance(n, ast.Assign) else n.target)}
        found += [f"{label}:{n.lineno} run.{n.attr}" for n in ast.walk(module) if isinstance(n, ast.Attribute)
                  and isinstance(n.value, ast.Name) and n.value.id in runs and n.attr not in own]
    return sorted(set(found))


def _run_readers() -> dict[str, ast.Module]:
    """Every module under src/ that names a backup folder or takes a run from restore, from the source."""
    found = {}
    for path in sorted((ROOT / "src").rglob("*.py")):
        tree = ast.parse(path.read_text(), str(path))
        if any((isinstance(n, ast.Attribute) and n.attr in FOLDERS) or (isinstance(n, ast.Name) and n.id in FOLDERS)
               or (isinstance(n, ast.arg) and n.arg in FOLDERS) or (isinstance(n, ast.Call) and _called(n) in
                                                                    {"_Run", "run_in"}) for n in ast.walk(tree)):
            found[path.relative_to(ROOT).as_posix()] = tree
    return found


def test_no_module_reads_a_runs_pieces_but_through_run():
    """restore_check (the nightly check) and every other module under src/ that reads from a backup folder copy or
    open nothing in it themselves: a run's pieces are read through restore's _Run, which follows no link, or not at
    all."""
    modules = _run_readers()
    assert {"src/steward/services/restore.py", "src/steward/services/restore_check.py",
            "src/steward/services/new_pc_restore.py", "src/steward/books/bootstrap.py",
            "src/steward_manager/restore_new.py", "src/steward_manager/update.py"} <= set(modules), sorted(modules)
    assert [f for name, module in modules.items() for f in _findings(module, name)] == []


# The guard's own test: each way of reading a run's piece it must see, and a clean use it must let be.
CAUGHT = {
    "open": "def f(settings, n):\n    return open(settings.backups_dir / n).read()\n",
    "sorted": "import shutil\ndef f(s, dst):\n    for p in sorted(s.backups_dir.iterdir()):\n"
              "        shutil.copyfile(p, dst / p.name)\n",
    "join": "import os\ndef f(s, n):\n    return open(os.path.join(s.backups_dir, n)).read()\n",
    "connect": "import sqlcipher3\ndef f(s, n):\n    return sqlcipher3.connect(str(s.backups_dir / n))\n",
    "max": "import shutil\ndef f(s, dst):\n    newest = max(s.backups_dir.glob('steward-directory-*.db'))\n"
           "    shutil.copyfile(newest, dst)\n",
    "helper": "def _read(p):\n    return p.read_bytes()\ndef f(restore_from, n):\n    return _read(restore_from / n)\n",
    "tarfile": "import tarfile\ndef f(s):\n    return tarfile.open(s.backup_folder / 'x.tar')\n",
    "listdir": "import os\ndef f(s):\n    for n in os.listdir(s.restore_from):\n"
               "        yield open(os.path.join(s.restore_from, n), 'rb').read()\n",
    "comprehension": "def f(s):\n    return [p.read_bytes() for p in s.backups_dir.rglob('*') if p.is_file()]\n",
    "picked": "import shutil\ndef f(s, dst):\n    copies = [p for p in s.backups_dir.iterdir() if p.name.endswith('.db')]\n"
              "    shutil.move(copies[0], dst)\n",
    "run": "from steward.services.restore import run_in\ndef f(folder, stamp):\n    run = run_in(folder, stamp)\n"
           "    return run._Run__folder\n",
    # Private #219: the ways the guard still missed.
    "subprocess": "import subprocess\ndef f(s, dst):\n"
                  "    subprocess.run(['cp', str(s.backups_dir / 'x.db'), str(dst)], check=True)\n",
    "subprocess_as": "import subprocess as sp\ndef f(s, dst):\n    sp.call(['cp', s.backups_dir / 'x.db', dst])\n",
    "subprocess_from": "from subprocess import check_output as out\ndef f(s):\n"
                       "    return out(['cat', s.restore_from / 'x.db'])\n",
    "os_system": "import os\ndef f(s, dst):\n    os.system(f'cp {s.backups_dir}/x.db {dst}')\n",
    "make_archive": "import shutil\ndef f(s, dst):\n"
                    "    return shutil.make_archive(str(dst), 'zip', root_dir=s.backups_dir)\n",
    "attribute": "class C:\n    def __init__(self, s):\n        self.where = s.backups_dir\n"
                 "    def read(self, n):\n        return open(self.where / n).read()\n",
    "attribute_of_another": "def keep(box, s):\n    box.where = s.restore_from\n"
                            "def read(box, n):\n    return (box.where / n).read_bytes()\n",
    "alias": "from shutil import copyfile as cp\ndef f(s, dst):\n    cp(s.backups_dir / 'x.db', dst)\n",
    "alias_run_in": "from steward.services.restore import run_in as a_run\ndef f(folder, stamp):\n"
                    "    run = a_run(folder, stamp)\n    return run._Run__folder\n",
    "module_level": "import shutil\nfrom steward.settings import settings\n"
                    "shutil.copyfile(settings.backups_dir / 'x.db', '/tmp/x.db')\n",
    "module_level_name": "from steward.settings import settings\nfolder = settings.backup_dir\n"
                         "TEXT = (folder / 'x.db').read_bytes()\n",
    "class_level": "from steward.settings import settings\nclass C:\n"
                   "    TEXT = open(settings.backups_dir / 'x.db').read()\n",
    "lambda": "def f(s):\n    read = lambda p: p.read_bytes()\n    return read(s.backups_dir / 'x.db')\n",
    "lambda_inline": "def f(s):\n    return list(map(lambda p: open(p).read(), s.backups_dir.iterdir()))\n",
    "lambda_key": "def f(s):\n    return sorted(s.backups_dir.iterdir(), key=lambda p: p.read_bytes())\n",
    "lambda_called": "def f(s):\n    return (lambda p: open(p).read())(s.backups_dir / 'x.db')\n",
    "lambda_module_level": "read = lambda s: open(s.backups_dir / 'x.db').read()\n",
}
CLEAN = ("from steward.services.restore import list_runs, run_in\n"
         "def f(s, dst, key):\n"
         "    stamp = list_runs(s.backups_dir)[0]['stamp']\n"
         "    run = run_in(s.backups_dir, stamp)\n"
         "    run.scan()\n"
         "    if run.has(f'steward-directory-{stamp}.db'):\n"
         "        run.copy(f'steward-directory-{stamp}.db', dst / 'directory.db')\n"
         "    n = len(list(s.backups_dir.iterdir()))\n"
         "    return open(dst / 'directory.db', 'rb').read(), open(key).read(), n\n")


# The same shapes with no run read in them: a run() that isn't subprocess's, an alias and a lambda given other paths,
# an attribute that holds a count.
CLEAN_OTHERS = ("import subprocess\nfrom shutil import copyfile as cp\n"
                "class Job:\n"
                "    def __init__(self, s):\n"
                "        self.where = s.data_dir\n"
                "        self.n = len(list(s.backups_dir.iterdir()))\n"
                "    def run(self, folder):\n"
                "        return self.n, open(self.where / 'x').read()\n"
                "def f(s, job, dst):\n"
                "    job.run(s.backups_dir)\n"
                "    subprocess.run(['true'], check=True)\n"
                "    cp(s.data_dir / 'a', dst)\n"
                "    return sorted(job.items, key=lambda p: p.read_bytes())\n"
                "LOG = open('/tmp/log').read()\n")


@pytest.mark.parametrize("how", sorted(CAUGHT))
def test_the_guard_sees_a_run_read_any_of_these_ways(how):
    assert _findings(ast.parse(CAUGHT[how]), how), CAUGHT[how]


@pytest.mark.parametrize("clean", [CLEAN, CLEAN_OTHERS])
def test_the_guard_lets_a_run_read_through_run_be(clean):
    assert _findings(ast.parse(clean), "clean") == []


def _run_methods() -> set[str]:
    tree = ast.parse((ROOT / "src/steward/services/restore.py").read_text())
    helper = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "_Run")
    return {f.name for f in helper.body if isinstance(f, ast.FunctionDef)}


def test_restore_check_takes_its_run_from_restore():
    tree = ast.parse((ROOT / "src/steward/services/restore_check.py").read_text())
    assert any(isinstance(n, ast.Call) and _called(n) == "run_in" for n in ast.walk(tree))
    used = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name)
            and n.value.id == "run"}
    assert {"scan", "has", "copy"} <= used <= _run_methods(), used


def test_the_nightly_check_keeps_one_mirrored_file_at_a_time_in_its_scratch_folder(vault, monkeypatch):  # noqa: F811
    """Each file copied out of the run is removed once it has been read, so the check never holds the whole mirror
    in /tmp (re-review 2, item 7)."""
    from datetime import datetime

    from steward.services import restore_check as rc
    vault.run(MON)
    vault.close()
    held = []
    real = rc.FileStore.read

    def read(self, fid):
        scratch = self.folder.parent
        held.append(sorted(p.relative_to(scratch).as_posix() for p in scratch.rglob("*")
                           if p.is_file() and p.parent.name.endswith("-files")))
        return real(self, fid)

    monkeypatch.setattr(rc.FileStore, "read", read)
    try:
        r = rc.restore_check(vault.books, vault.backups, now=datetime(2026, 11, 16, 9, 0))
    finally:
        vault.close()
    assert r.ok and r.files == 2, r.lines
    assert len(held) == 2 and all(len(h) == 1 for h in held), held
