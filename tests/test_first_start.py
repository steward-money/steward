"""steward serve on a first start: a key and empty books in an empty data folder only, and never a key beside books
(simple-install spec 8.5, D25)."""
import pytest
from typer.testing import CliRunner

from steward.books import guard
from steward.cli import app
from tests.books_fixtures import make_pre_books_vault

runner = CliRunner()

COMMANDS = (["serve"], ["init-key"], ["setup"], ["migrate"])


def stub_uvicorn(monkeypatch):
    import uvicorn
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: None)


def _install(settings):
    assert runner.invoke(app, ["init-key"]).exit_code == 0
    assert runner.invoke(app, ["migrate"]).exit_code == 0


def _books_with_a_file(settings):
    (settings.books_dir / "kept").mkdir(parents=True)
    (settings.books_dir / "kept" / "f").write_text("x")


def test_serve_on_an_empty_folder_makes_the_key_and_books_and_says_so(settings, monkeypatch):
    stub_uvicorn(monkeypatch)
    r = runner.invoke(app, ["serve"])
    assert r.exit_code == 0, r.output
    assert settings.key_path.exists() and settings.directory_path.exists() and settings.db_path.exists()
    assert guard.CREATED.format(data_dir=settings.data_dir) in r.output.replace("\n", " ")
    assert settings.key_path.read_text().strip() not in r.output


def test_serve_on_an_existing_install_says_nothing_new(settings, monkeypatch):
    _install(settings)
    key = settings.key_path.read_bytes()
    stub_uvicorn(monkeypatch)
    r = runner.invoke(app, ["serve"])
    assert r.exit_code == 0 and "New install" not in r.output and settings.key_path.read_bytes() == key


def test_setup_before_serve_still_works(settings, monkeypatch):      # spec 8.5
    assert runner.invoke(app, ["setup"]).exit_code == 0
    stub_uvicorn(monkeypatch)
    r = runner.invoke(app, ["serve"])
    assert r.exit_code == 0 and "New install" not in r.output


@pytest.mark.parametrize("args", COMMANDS)
@pytest.mark.parametrize("remove", [("steward.key",), ("steward.key", "steward.db"), ("steward.key", "directory.db")])
def test_no_command_makes_a_key_beside_books(settings, monkeypatch, args, remove):
    _install(settings)
    _books_with_a_file(settings)
    for name in remove:
        (settings.data_dir / name).unlink()
    stub_uvicorn(monkeypatch)
    r = runner.invoke(app, args)
    assert r.exit_code == 1 and not settings.key_path.exists(), (args, r.output)
    assert "Put the original steward.key back" in r.output and "init-key" not in r.output


def test_no_key_beside_an_empty_books_folder_and_the_databases_still_refuses(settings, monkeypatch):
    _install(settings)
    settings.key_path.unlink()
    stub_uvicorn(monkeypatch)
    for args in COMMANDS:
        r = runner.invoke(app, args)
        assert r.exit_code == 1 and not settings.key_path.exists(), (args, r.output)
        assert "(directory.db, steward.db)" in r.output.replace("\n", " "), r.output


@pytest.mark.parametrize("args", COMMANDS)
def test_books_without_a_directory_refuse(settings, monkeypatch, args):
    _install(settings)
    _books_with_a_file(settings)
    settings.directory_path.unlink()
    settings.db_path.unlink()
    stub_uvicorn(monkeypatch)
    r = runner.invoke(app, args)
    assert r.exit_code == 1 and "no directory.db" in r.output and not settings.db_path.exists()


def test_serve_refuses_a_key_with_no_books_and_migrate_still_makes_them(settings, monkeypatch):
    runner.invoke(app, ["init-key"])
    stub_uvicorn(monkeypatch)
    r = runner.invoke(app, ["serve"])
    assert r.exit_code == 1 and "`steward migrate`" in r.output and not settings.directory_path.exists()
    assert runner.invoke(app, ["migrate"]).exit_code == 0 and runner.invoke(app, ["serve"]).exit_code == 0


def test_serve_refuses_a_folder_that_holds_only_backups(settings, monkeypatch):       # Review Focus 2
    (settings.data_dir / "backups").mkdir()
    (settings.data_dir / "backups" / "steward-ours-20261101-030000.db").write_bytes(b"x")
    stub_uvicorn(monkeypatch)
    r = runner.invoke(app, ["serve"])
    assert r.exit_code == 1 and "backups/" in r.output and not settings.key_path.exists()


def test_not_empty_lists_at_most_five_names(settings, monkeypatch):
    for i in range(7):
        (settings.data_dir / f"n{i}").write_text("x")
    stub_uvicorn(monkeypatch)
    r = runner.invoke(app, ["serve"])
    out = r.output.replace("\n", " ")
    assert r.exit_code == 1 and "n0, n1, n2, n3, n4 and 2 more" in out and "n5" not in out


def test_lost_and_found_alone_counts_as_empty(settings, monkeypatch):
    (settings.data_dir / "lost+found").mkdir()
    stub_uvicorn(monkeypatch)
    assert runner.invoke(app, ["serve"]).exit_code == 0 and settings.directory_path.exists()


def test_a_key_file_outside_an_empty_folder_is_used_not_replaced(settings, monkeypatch, tmp_path_factory):
    secret = tmp_path_factory.mktemp("secret") / "steward_key"
    secret.write_text("5e" * 32 + "\n")
    secret.chmod(0o600)
    monkeypatch.setenv("STEWARD_KEY_FILE", str(secret))
    stub_uvicorn(monkeypatch)
    assert runner.invoke(app, ["serve"]).exit_code == 0
    assert secret.read_text() == "5e" * 32 + "\n" and not (settings.data_dir / "steward.key").exists()


def test_a_missing_data_folder_counts_as_empty(settings, monkeypatch):
    new = settings.data_dir / "new"
    monkeypatch.setenv("STEWARD_DATA_DIR", str(new))
    stub_uvicorn(monkeypatch)
    r = runner.invoke(app, ["serve"])
    assert r.exit_code == 0, r.output
    assert (new / "steward.key").exists() and (new / "directory.db").exists()
    assert guard.CREATED.format(data_dir=new) in r.output.replace("\n", " ")


def test_a_moved_household_book_and_a_lost_directory_keep_their_own_messages(settings, monkeypatch):
    make_pre_books_vault(settings)      # a key and a pre-books steward.db: serve moves it, as before
    stub_uvicorn(monkeypatch)
    r = runner.invoke(app, ["serve"])
    assert r.exit_code == 0 and settings.directory_path.exists() and "New install" not in r.output, r.output
    settings.directory_path.unlink()    # steward.db is now past 0008: the people lived only in directory.db
    r = runner.invoke(app, ["serve"])
    assert r.exit_code == 1 and "won't build an empty directory" in r.output.replace("\n", " "), r.output
    assert not settings.directory_path.exists()


def test_the_layout_names_what_it_found(settings):
    from steward.db.keys import ensure_key
    assert guard.read_layout(settings).empty
    ensure_key(settings.key_path)
    (settings.data_dir / "books").mkdir()
    (settings.data_dir / "lost+found").mkdir()
    (settings.data_dir / "zz").write_text("x")
    layout = guard.read_layout(settings)
    assert layout == guard.Layout(key=True, directory=False, household=False, books=False, others=("books", "zz"),
                                  key_in_folder=True)
    assert not layout.empty


def test_a_broken_key_link_is_named_and_serve_refuses(settings, monkeypatch):
    settings.key_path.symlink_to(settings.data_dir / "nowhere")
    stub_uvicorn(monkeypatch)
    r = runner.invoke(app, ["serve"])
    out = r.output.replace("\n", " ")
    assert r.exit_code == 1 and "steward.key (" in out and "holds  but" not in out
    assert settings.key_path.is_symlink() and not settings.key_path.resolve().exists()


def test_a_key_that_is_a_directory_is_named_and_serve_refuses(settings, monkeypatch):
    settings.key_path.mkdir()
    stub_uvicorn(monkeypatch)
    r = runner.invoke(app, ["serve"])
    out = r.output.replace("\n", " ")
    assert r.exit_code == 1 and "steward.key (" in out and "holds  but" not in out
    assert settings.key_path.is_dir() and not any(settings.key_path.iterdir())

