import dataclasses
import json
import os
import threading
import stat
from datetime import datetime, timedelta, timezone

import httpx2
import pytest
from hypothesis import HealthCheck, given, settings, strategies as st

from steward_gateway import pairing, window
from steward_gateway.pairing import PairRefused, arm, claim, waiting
from steward_gateway.secrets import set_api_key, write_private

NOW = datetime(2026, 11, 26, 12, tzinfo=timezone.utc)
KEY = "test-key-" + "A1b2" * 12


def ollama(*names):
    return httpx2.Client(transport=httpx2.MockTransport(
        lambda request: httpx2.Response(200, json={"models": [{"name": n} for n in names]})))


def away():
    def handler(request):
        raise httpx2.ConnectError("down")
    return httpx2.Client(transport=httpx2.MockTransport(handler))


def test_status_says_what_is_set_up_and_never_the_values(gw_cfg):
    assert window.status(gw_cfg, NOW, http=ollama()) == {
        "key": False, "paired": False, "pair_waiting": False,
        "ollama": {"where": "docker", "answering": True, "models": {"sorting": False, "scans": False}}}
    set_api_key(gw_cfg, KEY)
    write_private(gw_cfg.token_path, "t" * 64)
    arm(gw_cfg, "K7M-4QX", NOW)
    out = window.status(gw_cfg, NOW, http=ollama(gw_cfg.categorizer_model, gw_cfg.statement_vision_model + ":latest"))
    assert (out["key"], out["paired"], out["pair_waiting"]) == (True, True, True)
    assert out["ollama"]["models"] == {"sorting": True, "scans": True}
    text = json.dumps(out)
    assert KEY not in text and "t" * 64 not in text and "K7M" not in text


def test_a_pairing_stops_waiting_after_ten_minutes_or_five_wrong_codes(gw_cfg):
    assert not waiting(gw_cfg, NOW)
    arm(gw_cfg, "K7M-4QX", NOW)
    assert waiting(gw_cfg, NOW + timedelta(minutes=9, seconds=59))
    assert not waiting(gw_cfg, NOW + timedelta(minutes=10))
    arm(gw_cfg, "K7M-4QX", NOW)
    for _ in range(5):
        with pytest.raises(PairRefused):
            claim(gw_cfg, "ZZZ-ZZZ", NOW)
    assert not waiting(gw_cfg, NOW)


def test_a_bad_pending_file_is_not_waiting_and_does_not_raise(gw_cfg):
    write_private(gw_cfg.pending_pair_path, "not json")
    assert not pairing.waiting(gw_cfg, NOW)
    write_private(gw_cfg.pending_pair_path, json.dumps({"expires": "yesterday-ish"}))
    assert not pairing.waiting(gw_cfg, NOW)
    gw_cfg.pending_pair_path.write_text("{}")
    os.chmod(gw_cfg.pending_pair_path, 0o644)
    assert not pairing.waiting(gw_cfg, NOW)


def test_ollama_away_is_answering_false_and_no_models(gw_cfg):
    out = window.status(gw_cfg, NOW, http=away())
    assert out["ollama"] == {"where": "docker", "answering": False, "models": {"sorting": False, "scans": False}}


def test_ollama_answering_with_an_error_status_is_not_answering(gw_cfg):
    http = httpx2.Client(transport=httpx2.MockTransport(lambda r: httpx2.Response(500)))
    assert window.status(gw_cfg, NOW, http=http)["ollama"]["answering"] is False


def test_a_key_file_others_can_read_counts_as_no_key(gw_cfg):
    set_api_key(gw_cfg, KEY)
    os.chmod(gw_cfg.env_path, 0o644)
    write_private(gw_cfg.token_path, "t" * 64)
    os.chmod(gw_cfg.token_path, 0o644)
    out = window.status(gw_cfg, NOW, http=ollama())
    assert out["key"] is False and out["paired"] is False


def test_an_empty_token_file_is_not_paired(gw_cfg):
    write_private(gw_cfg.token_path, "\n")
    assert window.status(gw_cfg, NOW, http=ollama())["paired"] is False


# Ollama's own app, and pulling into it

@pytest.fixture
def app_cfg(gw_cfg):
    return dataclasses.replace(gw_cfg, ollama_app=True, ollama_url="http://host.docker.internal:11434", network="compose")


def answering(body: bytes):
    return httpx2.Client(transport=httpx2.MockTransport(lambda request: httpx2.Response(200, content=body)))


def L(status, digest=None, total=None, completed=None, **extra):
    d = {"status": status, **extra}
    if digest:
        d.update(digest=digest, total=total, completed=completed)
    return json.dumps(d)


def pulling(lines, seen=None, after=None):
    """An Ollama that streams these lines; after(n) runs as the n-th line is sent. Requests land in `seen`."""
    def stream():
        for n, line in enumerate(lines):
            if after:
                after(n)
            yield (line + "\n").encode()

    def handler(request):
        if seen is not None:
            seen.append(json.loads(request.content))
        return httpx2.Response(200, content=stream())
    return httpx2.Client(transport=httpx2.MockTransport(handler))


@pytest.mark.parametrize("body", [b"<html>router</html>", b'{"version": 7}', b'{"version": "' + b"9" * 80 + b'"}',
                                  b"[]", b""])
def test_only_ollamas_own_answer_counts(body):
    assert window.ollama_app(http=answering(body)) == {"answering": False, "version": None}


def test_ollama_answering_gives_its_version():
    assert window.ollama_app(http=answering(b'{"version": "0.13.5"}')) == {"answering": True, "version": "0.13.5"}
    assert window.ollama_app(http=away()) == {"answering": False, "version": None}


def test_status_says_where_ollama_is(app_cfg):
    assert window.status(app_cfg, NOW, http=ollama())["ollama"]["where"] == "app"


def test_a_pull_writes_its_progress_and_ends_done(app_cfg):
    out = window.pull(app_cfg, "sorting", http=pulling([L("pulling manifest"), L("pulling aa", "sha256:aa", 100, 40),
                                                        L("pulling aa", "sha256:aa", 100, 100), L("success")]))
    assert out == {"ok": True, "why": None}
    assert window.pull_status(app_cfg) == {"which": "sorting", "state": "done", "done_bytes": 100, "total_bytes": 100}
    assert stat.S_IMODE((app_cfg.state_dir / "pull.json").stat().st_mode) == 0o600


def recording(monkeypatch):
    writes = []
    real = window._write_pull

    def write(cfg, which, state, done, total):
        writes.append((state, done, total))
        real(cfg, which, state, done, total)
    monkeypatch.setattr(window, "_write_pull", write)
    return writes


def test_progress_is_written_at_most_once_a_second(app_cfg, monkeypatch):
    writes = recording(monkeypatch)
    ticks = iter(range(0, 1000))                       # the clock moves 0.4 s per reading
    lines = [L("pulling aa", "sha256:aa", 100, n) for n in range(10, 100, 10)] + [L("success")]
    window.pull(app_cfg, "scans", http=pulling(lines), clock=lambda: next(ticks) * 0.4)
    assert writes[-1] == ("done", 100, 100)
    assert [w[0] for w in writes].count("pulling") <= 5       # 9 lines over about 4 s: far fewer writes than lines


def test_status_only_lines_keep_a_long_pull_reading_pulling(app_cfg):
    path = app_cfg.state_dir / "pull.json"
    ticks = iter(range(0, 10**6, 40))                    # 40 s a reading, past STALE_S every time
    seen = []

    def after(n):
        if n == 1:
            os.utime(path, (1, 1))                       # the file has sat untouched since long ago
        if n == 2:                                       # the status-only line before this one rewrote it
            seen.append(window.pull_status(app_cfg)["state"])
    out = window.pull(app_cfg, "scans", http=pulling(
        [L("pulling aa", "sha256:aa", 100, 100), L("verifying sha256 digest"), L("writing manifest"), L("success")],
        after=after), clock=lambda: next(ticks))
    assert out["ok"] and seen == ["pulling"]


def test_the_heartbeat_rewrites_the_file_while_the_stream_is_silent(app_cfg, monkeypatch):
    monkeypatch.setattr(window, "HEARTBEAT_S", 0.01)
    beats = []
    real = window._write_pull
    monkeypatch.setattr(window, "_write_pull", lambda *a: (beats.append(a[2]), real(*a))[1])
    gate = threading.Event()

    def after(n):
        if n == 1:
            assert gate.wait(5)                          # silent until the heartbeat has written twice

    def count(*a):
        beats.append(a[2])
        if beats.count("pulling") >= 3:
            gate.set()
        real(*a)
    monkeypatch.setattr(window, "_write_pull", count)
    assert window.pull(app_cfg, "scans", http=pulling([L("pulling manifest"), L("success")], after=after))["ok"]
    assert beats.count("pulling") >= 3


def test_a_pull_asks_only_for_the_configured_model(app_cfg):
    seen = []
    window.pull(app_cfg, "scans", http=pulling([L("success")], seen))
    assert seen == [{"model": app_cfg.statement_vision_model, "stream": True}]
    seen.clear()
    window.pull(app_cfg, "sorting", http=pulling([L("success")], seen))
    assert seen[0]["model"] == app_cfg.categorizer_model


def test_cancel_ends_a_pull_and_clears_the_flag(app_cfg):
    flag = app_cfg.state_dir / "pull-cancel"
    out = window.pull(app_cfg, "sorting", http=pulling(
        [L("pulling aa", "sha256:aa", 100, 10), L("pulling aa", "sha256:aa", 100, 50), L("success")],
        after=lambda n: window.pull_cancel(app_cfg) if n == 1 else None))
    assert out == {"ok": False, "why": "cancelled"} and not flag.exists()
    assert window.pull_status(app_cfg)["state"] == "cancelled"


def test_stop_during_a_silent_stream_ends_the_pull_at_the_next_heartbeat(app_cfg, monkeypatch):
    """Ollama can be silent for minutes (hashing a big model). Stop is read by the heartbeat too, which closes the
    stream, so the pull ends then and not when the next line comes."""
    monkeypatch.setattr(window, "HEARTBEAT_S", 0.01)
    closed = threading.Event()

    class Silent(httpx2.SyncByteStream):
        def __iter__(self):
            yield (L("pulling aa", "sha256:aa", 100, 10) + "\n").encode()
            window.pull_cancel(app_cfg)                  # Stop, pressed while Ollama says nothing
            assert closed.wait(10), "the stream was never closed"
            raise httpx2.ReadError("closed")

        def close(self):
            closed.set()
    client = httpx2.Client(transport=httpx2.MockTransport(lambda request: httpx2.Response(200, stream=Silent())))
    out = window.pull(app_cfg, "sorting", http=client)
    assert out == {"ok": False, "why": "cancelled"} and not (app_cfg.state_dir / "pull-cancel").exists()
    assert window.pull_status(app_cfg)["state"] == "cancelled"


@pytest.mark.parametrize("lines", [[L("pulling aa", "sha256:aa", 100, 10)],
                                   [L("pulling aa", "sha256:aa", 100, 10), json.dumps({"error": "pull model manifest: file does not exist"})]])
def test_a_dropped_stream_or_an_error_line_ends_as_failed(app_cfg, lines):
    assert window.pull(app_cfg, "sorting", http=pulling(lines)) == {"ok": False, "why": "failed"}
    assert window.pull_status(app_cfg)["state"] == "failed"


def test_no_answer_ends_as_failed_with_its_own_reason(app_cfg):
    assert window.pull(app_cfg, "sorting", http=away()) == {"ok": False, "why": "no_answer"}
    assert window.pull_status(app_cfg)["state"] == "failed"


_line = st.tuples(st.sampled_from(["sha256:a", "sha256:b", "sha256:c"]), st.integers(1, 500), st.integers(-5, 800))


@given(st.lists(_line, min_size=1, max_size=25))
@settings(max_examples=60, suppress_health_check=[HealthCheck.function_scoped_fixture])
def test_progress_never_goes_backwards_or_past_its_total(app_cfg, monkeypatch, rows):
    writes = recording(monkeypatch)
    window.pull(app_cfg, "sorting", http=pulling([L("pulling", d, t, c) for d, t, c in rows]),
                clock=iter(range(0, 10**6, 2)).__next__)          # two seconds a reading: every line is written
    assert all(done <= total for _, done, total in writes)
    assert [w[1] for w in writes] == sorted(w[1] for w in writes)


def test_a_pull_left_by_a_killed_process_reads_stopped(app_cfg):
    write_private(app_cfg.state_dir / "pull.json", json.dumps(
        {"which": "scans", "state": "pulling", "done_bytes": 5, "total_bytes": 9}))
    mtime = (app_cfg.state_dir / "pull.json").stat().st_mtime
    assert window.pull_status(app_cfg, now=mtime + 5)["state"] == "pulling"
    assert window.pull_status(app_cfg, now=mtime + 31)["state"] == "stopped"
    assert window.pull_status(dataclasses.replace(app_cfg, state_dir=app_cfg.state_dir / "none"))["state"] == "none"


def test_without_the_app_setting_nothing_is_asked_of_ollama(gw_cfg):
    def handler(request):
        raise AssertionError("no request expected")
    http = httpx2.Client(transport=httpx2.MockTransport(handler))
    assert window.pull(gw_cfg, "sorting", http=http) == {"ok": False, "why": "not_app"}
