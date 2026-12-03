"""Makes data/ and expected.json, an install as Steward 0.1.2 left it, for tests/test_upgrade_from_0_1_2.py.

Run it with 0.1.2's own code, never this branch's (simple-install spec 8.5, plan Task 9). From this repo:
    git worktree add <tmp>/steward-0.1.2 c26024b9
    PYTHONPATH=<tmp>/steward-0.1.2/src STEWARD_DATA_DIR=<this folder>/data \\
        STEWARD_BASE_URL=http://localhost:8420 STEWARD_ENV=test <python> <this folder>/make_data.py
then remove the worktree. The key is test-only and low entropy; it's deleted at the end and the test writes it again.
"""
import json
import os
import shutil
import sys
from datetime import date
from pathlib import Path

FIXTURE_KEY = "5e" * 32
HERE = Path(__file__).resolve().parent


def main() -> None:
    import importlib.util
    import steward
    if importlib.util.find_spec("steward.books.guard") is not None:
        sys.exit("This is newer than 0.1.2's code. Set PYTHONPATH to a 0.1.2 worktree's src.")
    sys.path.insert(0, str(Path(steward.__file__).resolve().parents[2]))   # 0.1.2's tests/factories.py
    data = Path(os.environ["STEWARD_DATA_DIR"]).resolve()
    if data != HERE / "data":
        sys.exit(f"STEWARD_DATA_DIR must be {HERE / 'data'}")
    if data.exists():
        shutil.rmtree(data)
    data.mkdir()
    key = data / "steward.key"
    fd = os.open(key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(FIXTURE_KEY + "\n")

    from typer.testing import CliRunner
    from steward.cli import app
    runner = CliRunner()
    for args in (["init-key"], ["migrate"],
                 ["create-user", "alex", "alex@example.com", "Alex", "--password", "upgrade-pass-12"]):
        r = runner.invoke(app, args)
        if r.exit_code != 0:
            sys.exit(f"steward {args[0]} failed: {r.output}")
    assert key.read_text().strip() == FIXTURE_KEY, "init-key replaced the key"

    from sqlalchemy.orm import Session
    from steward.books.people import attach_people
    from steward.books.registry import open_books
    from steward.settings import Settings
    from tests.factories import TEST_BOOK_KEY, make_account, make_txn
    books = open_books(Settings())
    try:
        ours = books.book("ours")
        with Session(books.engine_for(ours)) as db:
            attach_people(db, lambda: books.people(ours.id))
            db.info[TEST_BOOK_KEY] = (books, ours.id)
            a = make_account(db, name="Checking")
            make_txn(db, a, date(2026, 11, 3), -4250, "GROCERY MART 0042")
            make_txn(db, a, date(2026, 11, 5), -1899, "CORNER CAFE")
            make_txn(db, a, date(2026, 11, 7), 250000, "PAYROLL DEPOSIT")
    finally:
        books.dispose()

    (HERE / "expected.json").write_text(json.dumps(
        {"users": ["alex"], "books": {"ours": {"accounts": 1, "transactions": 3}}}, indent=2) + "\n")
    key.unlink()
    shutil.rmtree(data / "backups", ignore_errors=True)
    print("\n".join(sorted(str(p.relative_to(data)) for p in data.rglob("*"))))


if __name__ == "__main__":
    main()
