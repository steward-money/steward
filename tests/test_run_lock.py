"""One Steward per data folder (simple-install 3b)."""
import pytest

from steward.books.guard import read_layout
from steward.books.run_lock import AlreadyRunning, held, hold


def test_a_second_hold_on_the_same_folder_is_refused(tmp_path):
    with hold(tmp_path):
        assert held(tmp_path)
        with pytest.raises(AlreadyRunning), hold(tmp_path):
            pass
    assert not held(tmp_path)


def test_the_lock_file_never_makes_a_folder_look_used(settings):
    settings.data_dir.mkdir(exist_ok=True)
    with hold(settings.data_dir):
        pass
    assert read_layout(settings).empty


def test_held_never_creates_the_folder(tmp_path):
    assert not held(tmp_path / "nope") and not (tmp_path / "nope").exists()
