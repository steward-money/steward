"""Seconds on the clock, for a report's TIME rows. Outside tests/perf a test reads no clock of its own
(tests/test_determinism_ratchet.py, py-wall-clock): a wait's deadline is wait_until()'s (tests/waiting.py), and a
measurement is one of these. Standard library only: the real-Docker driver (tests/real_docker) runs with nothing
installed."""
from __future__ import annotations

import time


class Stopwatch:
    """Started when made. seconds() is how long ago that was, and may be read more than once."""

    def __init__(self) -> None:
        self._began = time.monotonic()

    def seconds(self) -> float:
        return time.monotonic() - self._began
