"""Timing the work where it runs (simple install, "This computer"): the pages and one plan solve are timed in a
throwaway vault, in this process with no socket, so the answer is how this machine runs Steward, not how a network
does. The books on this machine are never opened: `machine-check time` makes its own folder and removes it."""
import asyncio
import os
import platform
import statistics
import time
from collections.abc import Callable
from pathlib import Path
from typing import TypedDict

import httpx2
from sqlalchemy.orm import Session

from steward_pdf import sandbox

PAGES = {"home": "/api/b/ours/home", "spending": "/api/b/ours/spending",
         "review": "/api/b/ours/review", "plan": "/api/b/ours/plan"}
REPEATS = 3
WALL_S = 90
SAVE_MORE = (5_000, 10_000, 15_000)     # three different levers, so each solve misses the plan's result cache


class Timings(TypedDict):
    pages_ms: dict[str, float]
    plan_ms: float | None
    pdf: dict
    machine: str
    cpus: int


class TooSlow(Exception):
    """The run went past its wall clock."""


def seed_sample(db: Session, book_id: int) -> None:
    """One year of the demo household in the book. Its people and their seen profiles are made by time_jobs, which
    holds the directory."""
    from steward.demo import seed
    from steward.deps import today
    seed(db, years=1, end=today())


def _pdf(confinement) -> dict:
    report = confinement()
    if not report:
        return {"confined": False, "reason": "unknown"}
    # "confined" is the one rule for opening PDFs (can_wall), not the filter alone: the manager shows Reading PDFs
    # from it, and a filter-only machine's PDFs go to the gateway, so it must not read as able here.
    return {**{k: report[k] for k in sorted(sandbox.CONFINED_KEYS) if k in report},
            "confined": sandbox.can_wall(report), "reason": report.get("reason")}


def time_jobs(workdir: Path, *, seed: Callable[[Session, int], None] | None = None,
              clock: Callable[[], float] = time.perf_counter, confinement=sandbox.confinement,
              deadline_s: float = WALL_S) -> Timings:
    from steward.app import create_app
    from steward.books.registry import open_books
    from steward.db.keys import ensure_key
    from steward.demo import DEMO_LOGINS, mark_profiles_seen, seed_people
    from steward.settings import Settings

    seed = seed or seed_sample                    # looked up now, so a test can swap the module's own
    started = clock()
    # Every path setting is pinned inside the throwaway folder: STEWARD_KEY_FILE, STEWARD_BACKUP_DIR and the rest of
    # the environment must never reach the real vault.
    settings = Settings(_env_file=None, data_dir=workdir, env="demo", key_file=workdir / "steward.key",
                        backup_dir=workdir / "backups", export_tmp_dir=workdir)
    ensure_key(settings.key_path)
    books = open_books(settings)
    try:
        ours = books.book("ours")
        with Session(books.engine_for(ours)) as db:
            seed(db, ours.id)
            db.commit()
        with Session(books.directory) as ddb:
            people = seed_people(ddb, ours.id)
        with Session(books.engine_for(ours)) as db:
            mark_profiles_seen(db, people)
        app = create_app(settings, books)
        pages, plan = asyncio.run(_measure(app, DEMO_LOGINS[0], clock, started, deadline_s))
    finally:
        books.dispose()
    return {"pages_ms": pages, "plan_ms": plan, "pdf": _pdf(confinement),
            "machine": platform.machine(), "cpus": os.cpu_count() or 1}


async def _measure(app, login, clock, started: float, deadline_s: float):
    pages: dict[str, float] = {}
    plan: float | None = None

    async def timed(call) -> tuple[float, httpx2.Response]:
        t0 = clock()
        r = await call()
        t1 = clock()
        if t1 - started > deadline_s:
            raise TooSlow
        r.raise_for_status()
        return (t1 - t0) * 1000, r

    async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url="https://localhost") as c:   # the session cookie is Secure
        r = await c.post("/api/auth/login", json={"username": login[0], "password": login[3]})
        r.raise_for_status()
        set_up = True
        for name, path in PAGES.items():
            _, r = await timed(lambda: c.get(path))                     # the warm-up, not counted
            if name == "plan" and "setup" in r.json():
                set_up = False
            runs = [(await timed(lambda: c.get(path)))[0] for _ in range(REPEATS)]
            pages[name] = statistics.median(runs)
        if set_up:
            solves = [(await timed(lambda v=v: c.post(PAGES["plan"] + "/preview",
                                                      json={"assumed": {"save_more_monthly_cents": v}})))[0]
                      for v in SAVE_MORE]
            plan = statistics.median(solves)
    return pages, plan
