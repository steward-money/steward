"""An update of an install with no account yet (3c's review, after class C): `steward backup` makes no run of it, so
nothing lands in the person's backup folder, and the update keeps its own copy with `steward keep`, a kept set in
Steward's data folder. These run Steward's own commands for real on an empty install, behind the fakes' runners and
execs (the manager's /data is the install's data folder), and the new version's start migrates the directory, so the
old version would refuse it: a rollback ends exactly as before the update, and a finished one leaves no copy."""
import contextlib
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from typer.testing import CliRunner

from steward.books.registry import open_books
from steward.books.run_lock import hold
from steward.cli import app
from steward.db.engine import allow_writes, make_engine
from steward.db.keys import directory_key, ensure_key, read_key
from steward.services import restore as rs
from steward.services.backup import list_runs
from steward.services.restore import KEPT_DIR, KEPT_NOTE, kept
from steward_manager.engine import ExecCmd
from steward_manager.update import JOURNAL_FILE, Updater
from tests.manager_fakes import Crash, FakeUvicorn, UpdateWorld

REAL = {ExecCmd.BACKUP, ExecCmd.KEEP, ExecCmd.BACKUPS, ExecCmd.RESTORE, ExecCmd.RESTORE_RESUME, ExecCmd.REMOVE_KEPT}
NEWER = "f" * 12                     # a directory revision no Steward knows: the new version's migration


def live(data: Path) -> dict[str, str]:
    """{relative path: sha256} of the books: the directory, ours and books/, each .db with its -wal and -shm."""
    names = ("directory.db", "steward.db", "books")
    return {p.relative_to(data).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(data.rglob("*")) if p.is_file() and p.relative_to(data).parts[0].split("-")[0] in names}


def revision(data: Path) -> str:
    eng = make_engine(data / "directory.db", directory_key(read_key(data / "steward.key")))
    try:
        with eng.connect() as c:
            return c.exec_driver_sql("SELECT version_num FROM alembic_version").scalar()
    finally:
        eng.dispose()


def migrate(data: Path) -> None:
    """What a newer Steward's migration does to the directory when it starts: a table and a revision the old one
    doesn't know."""
    eng = make_engine(data / "directory.db", directory_key(read_key(data / "steward.key")))
    raw = eng.raw_connection()
    try:
        allow_writes(raw)
        raw.driver_connection.execute("CREATE TABLE IF NOT EXISTS newer_thing (id INTEGER PRIMARY KEY)")
        raw.driver_connection.execute(f"UPDATE alembic_version SET version_num = '{NEWER}'")
        raw.driver_connection.commit()
    finally:
        raw.close()
        eng.dispose()


class RealSteward:
    """Steward's commands behind the fakes' runners and execs, on the install in `data`."""

    def __init__(self, world: UpdateWorld, data: Path) -> None:
        self.world, self.data = world, data
        self.ran: list[str] = []
        self._answers: dict[str, tuple] = {}
        self._run_hook, self._exec_hook = world.docker.run_hook, world.docker.exec_hook
        world.docker.run_hook, world.docker.exec_hook = self.run, self.exec
        up = world.steward_up

        def steward_up(profiles=()):
            up(profiles)
            if world.project_digest() == world.new_digest:
                migrate(data)
        world.steward_up = steward_up

    def _steward(self, cmd: ExecCmd, env: list[str]) -> tuple:
        here = {k: (str(self.data) + v[len("/data"):] if v == "/data" or v.startswith("/data/") else v)
                for k, v in (e.split("=", 1) for e in env)}
        here.setdefault("STEWARD_DATA_DIR", str(self.data))
        self.ran.append(cmd.name)
        r = CliRunner().invoke(app, list(cmd.value[1:]), env=here)
        return r.exit_code, r.stdout.encode()

    def run(self, runner_id: str, cmd: ExecCmd, body: dict) -> tuple | None:
        if cmd not in REAL:
            return self._run_hook(runner_id, cmd, body)
        if runner_id not in self._answers:          # the fake asks once on wait and again for the logs
            self._answers[runner_id] = self._steward(cmd, body.get("Env", []))
        return self._answers[runner_id]

    def exec(self, container_id: str, cmd: ExecCmd) -> tuple | None:
        if cmd not in REAL:
            return self._exec_hook(container_id, cmd)
        return self._steward(cmd, self.world.docker.exec_env)


@pytest.fixture
def empty(settings) -> Path:
    """An install with no account yet: its key, and the directory and ours as Steward makes them."""
    ensure_key(settings.key_path)
    open_books(settings).dispose()
    assert settings.key_path == settings.data_dir / "steward.key"
    return settings.data_dir


@pytest.fixture
def world(tmp_path_factory, monkeypatch, empty) -> UpdateWorld:
    w = UpdateWorld(tmp_path_factory.mktemp("world"))
    w.record_update(monkeypatch)
    return w


def test_a_migrating_update_of_an_install_with_no_account_rolls_back_exactly(world, empty, settings):
    before, at = live(empty), revision(empty)
    steward = RealSteward(world, empty)
    world.deps.rehearse_rollback = True           # STEWARD_MANAGER_REHEARSE_ROLLBACK: rolled back once it answers
    world.offer()
    Updater(world.deps, sleep=world.sleep, monotonic=world.clock).run("0.3.0")
    j = world.journal()
    assert (j["phase"], j["error"], j["backup_stamp"]) == ("rolled_back", "no_answer", None)
    assert world.project_digest() == world.old_digest
    # The books are exactly as before the update, at the revision the old version knows.
    assert revision(empty) == at != NEWER
    assert live(empty) == before
    assert steward.ran[:2] == ["BACKUP", "KEEP"] and "RESTORE" in steward.ran
    # The copy was put back, so it is gone; the migrated books are kept, as after any restore.
    sets = kept(settings)
    assert [k["restored"] for k in sets] == [f"kept:{j['before']}"] and sets[0]["id"] == j["kept"]
    # Nothing landed in the person's backup folder.
    assert list_runs(empty / "backups") == [] and not (empty / "backups").exists()


def test_a_finished_update_of_an_install_with_no_account_leaves_no_copy(world, empty, settings):
    steward = RealSteward(world, empty)
    world.offer()
    seen = []
    real_start = world.steward_up

    def start(profiles=()):
        folder = empty / KEPT_DIR                                  # the copy is there while it runs
        seen.append(sorted(p.name for p in folder.iterdir()) if folder.is_dir() else [])
        real_start(profiles)
    world.steward_up = start
    removed = []
    real_exec = world.docker.exec_hook

    def exec_noting(container_id, cmd):
        if cmd is ExecCmd.REMOVE_KEPT:
            removed.extend(e.removeprefix("STEWARD_KEPT_ID=") for e in world.docker.exec_env
                           if e.startswith("STEWARD_KEPT_ID="))
        return real_exec(container_id, cmd)
    world.docker.exec_hook = exec_noting
    Updater(world.deps, sleep=world.sleep, monotonic=world.clock).run("0.3.0")
    j = world.journal()
    assert (j["phase"], j["backup_stamp"]) == ("done", None)
    # The one copy there while the new version started is the one the update then had Steward remove, and once it is
    # removed the journal forgets it.
    (removed_id,) = removed
    assert seen == [[removed_id]] and j["before"] is None
    assert steward.ran == ["BACKUP", "KEEP", "REMOVE_KEPT"]
    assert kept(settings) == [] and list((empty / KEPT_DIR).iterdir()) == []
    assert revision(empty) == NEWER
    assert list_runs(empty / "backups") == [] and not (empty / "backups").exists()


CUTS = 36           # every side effect of either way (test_the_cut_offs_reach_the_copy_the_switch_and_the_end)


@pytest.mark.parametrize("rehearse", [False, True])
@pytest.mark.parametrize("cut", range(CUTS))
def test_an_update_of_an_install_with_no_account_cut_off_anywhere_ends_all_old_or_all_new(world, empty, settings, cut,
                                                                                          rehearse):
    before, at = live(empty), revision(empty)
    RealSteward(world, empty)
    world.offer()
    world.deps.rehearse_rollback = rehearse
    world.crash_on_side_effect(cut)
    with contextlib.suppress(Crash):
        Updater(world.deps, sleep=world.sleep, monotonic=world.clock).run("0.3.0")
    world.stop_crashing()
    Updater(world.deps, sleep=world.sleep, monotonic=world.clock).resume()
    end = world.journal()["phase"] if (world.state / JOURNAL_FILE).exists() else None
    assert end in {"done", "rolled_back", "abandoned", None}
    copies = [k for k in kept(settings) if k["restored"] == "copy"]
    if end == "done":
        assert not rehearse and revision(empty) == NEWER and world.project_digest() == world.new_digest
        assert copies == []
    else:
        assert live(empty) == before and revision(empty) == at and world.project_digest() == world.old_digest
        # A copy is left only by a cut at the journal write that would have named it: it stays, listed, unused.
        assert copies == [] or (end == "abandoned" and len(copies) == 1)
    assert list_runs(empty / "backups") == [] and not (empty / "backups").exists()


@pytest.mark.parametrize("rehearse", [False, True])
def test_the_cut_offs_reach_the_copy_the_switch_and_the_end(world, empty, rehearse):
    RealSteward(world, empty)
    world.offer()
    world.deps.rehearse_rollback = rehearse
    Updater(world.deps, sleep=world.sleep, monotonic=world.clock).run("0.3.0")
    end = (["run_once:RESTORE:new", "switch_back", "journal:rolled_back"] if rehearse
           else ["journal:done", "exec:REMOVE_KEPT"])
    assert len(world.effects) <= CUTS, " ".join(world.effects)
    assert {"run_once:KEEP:old", "journal:switching", "switch", "journal:starting", *end} <= set(world.effects)


def test_a_copy_the_finished_update_couldnt_remove_goes_at_the_windows_next_start(world, empty, settings, monkeypatch):
    """Steward refused to remove the copy just then: the journal still names it, and the window's next start resumes,
    which removes it and forgets it."""
    from steward_manager import server
    steward = RealSteward(world, empty)
    world.offer()

    def refusing(container_id, cmd):
        if cmd is ExecCmd.REMOVE_KEPT:
            return (1, b'{"refused": "running", "message": "A restore is running."}\n')
        return steward.exec(container_id, cmd)
    world.docker.exec_hook = refusing
    Updater(world.deps, sleep=world.sleep, monotonic=world.clock).run("0.3.0")
    j = world.journal()
    assert j["phase"] == "done" and j["before"] is not None
    assert [k["restored"] for k in kept(settings)] == ["copy"]
    world.docker.exec_hook = steward.exec
    order = []
    monkeypatch.setattr(server, "STATE", world.state)
    monkeypatch.setattr(server.Updater, "resume_in_background", lambda self: order.append("resume"))
    monkeypatch.setattr(server.uvicorn, "Server", FakeUvicorn(then=lambda app: order.append("listen")))
    server.serve()
    assert order == ["resume", "listen"]
    Updater(world.deps, sleep=world.sleep, monotonic=world.clock).resume()
    assert world.journal()["phase"] == "done" and world.journal()["before"] is None
    assert kept(settings) == []


# steward keep

def test_keep_copies_the_books_as_they_are_into_a_kept_set_and_nothing_else(empty, settings):
    books = live(empty)
    out = CliRunner().invoke(app, ["keep", "--json"])
    assert out.exit_code == 0, out.output
    (line,) = out.output.strip().splitlines()
    kept_id = json.loads(line)["kept"]
    folder = empty / KEPT_DIR / kept_id
    assert live(folder) == {k: v for k, v in books.items() if not k.endswith("-shm")}
    assert sorted(p.name for p in folder.iterdir() if p.is_file()) == sorted(
        [KEPT_NOTE, *(k for k in books if "/" not in k and not k.endswith("-shm"))])
    assert not list(folder.rglob("steward.key")) and read_key(settings.key_path) not in line
    assert [(k["id"], k["restored"]) for k in kept(settings)] == [(kept_id, "copy")]
    assert sorted(p.name for p in (empty / KEPT_DIR).iterdir()) == [kept_id]          # no .keeping left
    assert oct(folder.stat().st_mode & 0o777) == "0o700"
    assert live(empty) == books


def test_keep_refuses_while_steward_runs_and_writes_nothing(empty, settings):
    with hold(empty):
        out = CliRunner().invoke(app, ["keep", "--json"])
    assert out.exit_code == 1 and json.loads(out.output)["refused"] == "running"
    assert not (empty / KEPT_DIR).exists()


def test_keep_leaves_no_half_copy(empty, settings, monkeypatch):
    def full(src, dst):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(rs, "_copy", full)
    with pytest.raises(rs.RestoreRefused) as e:
        rs.keep(settings, now=datetime(2026, 11, 25, 9, 32, tzinfo=timezone.utc))
    assert e.value.code == "disk" and list((empty / KEPT_DIR).iterdir()) == []


def test_the_window_knows_an_updates_copy_by_steward_keeps_own_mark():
    """Backups.tsx lists a kept set whose `restored` is keep()'s mark under its own heading, not as a restore's."""
    text = (Path(__file__).resolve().parents[1] / "web/src/manager/screens/Backups.tsx").read_text()
    assert f"const KEEP_COPY = '{rs.KEEP_NOTE}';" in text
