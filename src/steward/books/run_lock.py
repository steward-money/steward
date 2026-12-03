"""One Steward per data folder: serve holds an advisory lock on <data dir>/.steward.lock for as long as it runs. The
manager's commands read `held` to know whether Steward is up, and a second `serve` on the same folder is refused."""
import fcntl
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

LOCK_NAME = ".steward.lock"
RUNNING = "Steward is already running on {data_dir}. Stop it first."


class AlreadyRunning(RuntimeError):
    """Another process holds the data folder's lock."""


@contextmanager
def hold(data_dir: Path) -> Iterator[None]:
    fd = os.open(data_dir / LOCK_NAME, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise AlreadyRunning(RUNNING.format(data_dir=data_dir)) from None
        yield
    finally:
        os.close(fd)        # closing releases the lock


def held(data_dir: Path) -> bool:
    """True while any process holds the lock. Never creates the folder or the file."""
    try:
        fd = os.open(data_dir / LOCK_NAME, os.O_RDWR)
    except OSError:
        return False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        return False
    finally:
        os.close(fd)
