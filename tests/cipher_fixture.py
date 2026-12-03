"""The book made by the x86_64 build, which tests/test_cipher.py opens on whichever machine runs it (the arm64 CI job
too), so a book carried between the two builds is proven to open. Tests never write to BOOK: they copy it to tmp_path.

To remake it (only on x86_64, where sqlcipher3-binary's wheel runs), then update its sha256 in export/binary_allow.toml:

    PYTHONPATH=src uv run python -m tests.cipher_fixture
"""
from __future__ import annotations

from pathlib import Path

from sqlalchemy import text

from steward.db.engine import make_engine

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_KEY = bytes(range(32)).hex()   # test-only; make_engine takes the raw 256-bit key as hex
MARKER = "written by the amd64 build"
BOOK = ROOT / "tests/fixtures/cipher/book-amd64.db"


def make(path: Path) -> None:
    """One table, note(body TEXT), holding MARKER, in DELETE journal mode so the book is a single file."""
    for p in (path, path.with_name(path.name + "-wal"), path.with_name(path.name + "-shm")):
        p.unlink(missing_ok=True)
    engine = make_engine(path, FIXTURE_KEY)
    try:
        with engine.begin() as c:
            c.execute(text("CREATE TABLE note (body TEXT)"))
            c.execute(text("INSERT INTO note VALUES (:m)"), {"m": MARKER})
        raw = engine.raw_connection()
        try:
            mode = raw.driver_connection.execute("PRAGMA journal_mode = DELETE").fetchone()[0]
            assert mode == "delete"
        finally:
            raw.close()
    finally:
        engine.dispose()


if __name__ == "__main__":
    make(BOOK)
    print(BOOK.relative_to(ROOT))
