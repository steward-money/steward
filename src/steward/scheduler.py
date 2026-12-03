import logging
import threading
from collections.abc import Callable
from datetime import datetime, timedelta

log = logging.getLogger("steward.scheduler")


class Scheduler:
    """Runs `job` every `interval_s` seconds on a daemon thread. Job errors are logged, never raised."""

    def __init__(self, interval_s: float, job: Callable[[], None], name: str = "steward-sync") -> None:
        self.interval_s, self.job = interval_s, job
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name=name, daemon=True)

    def _run(self) -> None:
        while not self._stop.wait(self.interval_s):
            try:
                self.job()
            except Exception as e:  # noqa: BLE001 - the thread must outlive any job failure
                log.warning("sync job failed: %s", type(e).__name__)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=5)


class WallClockTimer:
    """Says when `interval` of wall-clock time has passed since the last run, so time asleep or switched off counts.
    `first_last` gives the last run before this process started; it is asked once, on the first `due`. A clock set
    back before the last run counts as due once, so a wrong clock never stops the job for good."""

    def __init__(self, interval: timedelta, first_last: Callable[[], datetime | None]) -> None:
        self.interval, self._first_last = interval, first_last
        self._read, self._last = False, None

    def due(self, now: datetime) -> bool:
        if not self._read:
            self._last, self._read = self._first_last(), True
        return self._last is None or now < self._last or now - self._last >= self.interval

    def ran(self, now: datetime) -> None:
        self._read, self._last = True, now
