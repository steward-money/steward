"""The confined_child marker (spec C13): the tests that start the real confined child skip only where the sandbox isn't
built for the machine, the marker can't spread to a file outside the list, where it would quietly skip a test that
should run, and where the sandbox is required (STEWARD_REQUIRE_SANDBOX=1, set only in workflows) a skip is an error."""
import pytest

from tests.conftest import SANDBOX_FILES, refuse_a_skipped_sandbox, refuse_stray_markers, sandbox_runs_here


def test_the_marker_is_refused_outside_the_listed_files():
    refuse_stray_markers(sorted(SANDBOX_FILES))                     # the listed files pass
    with pytest.raises(pytest.UsageError, match="confined_child"):
        refuse_stray_markers(["tests/test_cipher.py"])


def test_a_required_sandbox_stops_the_run_instead_of_skipping():
    """In CI a green run in which the real child never started proves nothing."""
    refuse_a_skipped_sandbox("x86_64", True, 90)
    refuse_a_skipped_sandbox("riscv64", False, 90)                  # a desk without the sandbox still skips
    refuse_a_skipped_sandbox("riscv64", True, 0)                    # nothing marked was collected: nothing to require
    with pytest.raises(pytest.UsageError, match="STEWARD_REQUIRE_SANDBOX"):
        refuse_a_skipped_sandbox("riscv64", True, 1)
    refuse_a_skipped_sandbox("aarch64", True, 90)                   # arm64 confines: nothing would skip there
    with pytest.raises(pytest.UsageError, match="armv8l"):          # a 32-bit userland on an ARM kernel still would
        refuse_a_skipped_sandbox("armv8l", True, 1)


@pytest.mark.parametrize("machine, runs", [("x86_64", True), ("aarch64", True), ("i686", False), ("arm64", False),
                                           ("armv8l", False)])
def test_the_sandbox_tests_skip_only_where_it_cant_confine(machine, runs):
    assert sandbox_runs_here(machine) is runs
