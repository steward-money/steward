import json
import socket
import tempfile
from pathlib import Path

import pytest
from typer.testing import CliRunner

from steward.cli import app
from steward.services import machine_timing
from steward_pdf import sandbox
from tests.factories import make_ready_household

KEYS = {"pages_ms", "plan_ms", "pdf", "machine", "cpus"}


@pytest.fixture
def runner():
    return CliRunner()


def tiny_seed(db, book_id):
    """The made-up household with a dozen transactions: light, and the plan is set up."""
    make_ready_household(db)


def _confined(report):
    return lambda: report


def test_timing_never_touches_the_data_folder(runner, tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    (data / "sentinel").write_text("x")
    before = sorted((p.name, p.stat().st_mtime_ns) for p in data.iterdir())
    monkeypatch.setenv("STEWARD_DATA_DIR", str(data))
    monkeypatch.setattr(machine_timing, "seed_sample", tiny_seed)
    r = runner.invoke(app, ["machine-check", "time"])
    assert r.exit_code == 0, r.output
    out = json.loads(r.stdout)
    assert set(out) == KEYS
    assert set(out["pages_ms"]) == set(machine_timing.PAGES) and out["plan_ms"] is not None
    assert sorted((p.name, p.stat().st_mtime_ns) for p in data.iterdir()) == before


def test_timing_ignores_the_real_key_and_backup_settings(runner, tmp_path, monkeypatch):
    real_key = tmp_path / "real" / "steward.key"        # missing: reading or creating it would show
    real_backups = tmp_path / "real" / "backups"
    monkeypatch.setenv("STEWARD_KEY_FILE", str(real_key))
    monkeypatch.setenv("STEWARD_BACKUP_DIR", str(real_backups))
    monkeypatch.setenv("STEWARD_EXPORT_TMP_DIR", str(tmp_path / "real" / "tmp"))
    work = tmp_path / "work"
    work.mkdir()
    out = machine_timing.time_jobs(work, seed=tiny_seed, confinement=_confined({}))
    assert set(out) == KEYS
    assert not (tmp_path / "real").exists()
    assert (work / "steward.key").exists()


def test_timing_opens_no_connection(tmp_path, monkeypatch):
    def refuse(*a, **k):
        raise AssertionError("a socket was opened")
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    out = machine_timing.time_jobs(tmp_path, seed=tiny_seed, confinement=_confined({}))
    assert set(out) == KEYS


def test_each_page_is_the_median_of_three_after_a_warm_up(tmp_path):
    # Per page: a warm-up of 500 s (not counted), then runs of 5, 1 and 3 ms; then the plan's three solves.
    durations = []
    for _ in machine_timing.PAGES:
        durations += [500.0, 0.005, 0.001, 0.003]
    durations += [0.2, 0.9, 0.4]
    reads, t = [0.0], 0.0              # the run's start, then a (before, after) pair per request
    for d in durations:
        reads += [t, t + d]
        t += d
    seq = iter(reads)
    out = machine_timing.time_jobs(tmp_path, seed=tiny_seed, clock=lambda: next(seq), confinement=_confined({}),
                                   deadline_s=1e9)
    assert out["pages_ms"] == {n: pytest.approx(3.0) for n in machine_timing.PAGES}
    assert out["plan_ms"] == pytest.approx(400.0)


def test_a_plan_that_is_not_set_up_is_not_timed(tmp_path):
    out = machine_timing.time_jobs(tmp_path, seed=lambda db, book_id: None, confinement=_confined({}))
    assert out["plan_ms"] is None and set(out["pages_ms"]) == set(machine_timing.PAGES)


def test_a_run_past_the_deadline_stops_and_says_so(runner, tmp_path, monkeypatch):
    with pytest.raises(machine_timing.TooSlow):
        machine_timing.time_jobs(tmp_path / "a", seed=tiny_seed, deadline_s=-1)
    real = machine_timing.time_jobs
    monkeypatch.setattr(machine_timing, "time_jobs", lambda workdir: real(workdir, seed=tiny_seed, deadline_s=-1))
    r = runner.invoke(app, ["machine-check", "time"])
    assert r.exit_code == 1
    assert r.stdout.strip() == "The check took longer than 90 seconds."


def test_the_throwaway_vault_is_removed_even_on_failure(runner, monkeypatch):
    made = []
    real = tempfile.mkdtemp

    def mk(*a, **k):
        d = real(*a, **k)
        made.append(d)
        return d

    def boom(workdir, **k):
        assert (Path(workdir) / "anything").parent.exists()
        raise RuntimeError("no")

    monkeypatch.setattr(tempfile, "mkdtemp", mk)
    monkeypatch.setattr(machine_timing, "time_jobs", boom)
    r = runner.invoke(app, ["machine-check", "time"])
    assert r.exit_code != 0 and len(made) == 1 and made[0].split("/")[-1].startswith("steward-check-")
    assert not Path(made[0]).exists()


WALLED = {"confined": True, "seccomp": 2, "walled": True, "probe": "refused", "canary": "ok"}


@pytest.mark.parametrize("report, confined", [({}, False), (WALLED, True),
                                              ({**WALLED, "walled": False, "probe": "allowed"}, False)])
def test_pdfs_are_reported_as_the_sandbox_says(tmp_path, report, confined):
    out = machine_timing.time_jobs(tmp_path, seed=tiny_seed, confinement=_confined(report))
    assert out["pdf"]["confined"] is confined
    if not report:
        assert out["pdf"] == {"confined": False, "reason": "unknown"}
    else:
        assert set(sandbox.CONFINED_KEYS) <= set(out["pdf"])
