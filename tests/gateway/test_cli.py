import json
import os
import re
import stat
from datetime import datetime, timedelta, timezone

import anthropic
import pytest
from typer.testing import CliRunner

from steward_gateway import cli
from steward_gateway.ledger import Ledger
from steward_gateway.secrets import api_key
from tests.gateway.fake_anthropic import FakeAnthropic, Reply
from tests.servers import serve_in_thread

runner = CliRunner()


def test_pair_arms_the_window(gw_cfg, monkeypatch):
    monkeypatch.setattr(cli, "load_config", lambda: gw_cfg)
    r = runner.invoke(cli.app, ["pair", "ABCD-EFGH-JKMN-PQRS"])
    assert r.exit_code == 0 and gw_cfg.pending_pair_path.exists()
    assert "10 minutes" in r.output


def test_pair_with_no_code_shows_one_and_arms_it(gw_cfg, monkeypatch):
    from steward_gateway.pairing import claim
    monkeypatch.setattr(cli, "load_config", lambda: gw_cfg)
    r = runner.invoke(cli.app, ["pair"])
    m = re.search(r"Type this code in Steward: ([A-Z0-9]{3}-[A-Z0-9]{3})\nIt works for 10 minutes\.", r.output)
    assert r.exit_code == 0 and m
    expires = datetime.fromisoformat(json.loads(gw_cfg.pending_pair_path.read_text())["expires"])
    assert len(claim(gw_cfg, m[1].lower(), expires - timedelta(minutes=1))) == 64


def test_stop_and_start_chat(gw_cfg, monkeypatch):
    monkeypatch.setattr(cli, "load_config", lambda: gw_cfg)
    assert runner.invoke(cli.app, ["stop-chat"]).exit_code == 0 and gw_cfg.stop_flag_path.exists()
    assert runner.invoke(cli.app, ["start-chat"]).exit_code == 0 and not gw_cfg.stop_flag_path.exists()


def test_check_without_a_key_says_how_to_set_one(gw_cfg, monkeypatch):
    monkeypatch.setattr(cli, "load_config", lambda: gw_cfg)
    r = runner.invoke(cli.app, ["check"])
    assert r.exit_code == 1 and "docs/guides/gateway.md" in r.output


def test_check_key_sends_one_max_tokens_0_request_and_shows_the_cap(gw_cfg):
    fake = FakeAnthropic(lambda b, n: Reply([]))
    with serve_in_thread(fake.app()) as url:
        client = anthropic.Anthropic(api_key="test-key-not-real", base_url=url, max_retries=0)
        line = cli.check_key(gw_cfg, client, now=datetime(2026, 10, 20, 17, tzinfo=timezone.utc))
    assert line.startswith("The API key works. The fixed instructions are ")
    assert line.endswith("This month: $0 of $10 used.") or "of $10 used." in line
    assert [r["max_tokens"] for r in fake.requests] == [0]
    sent = Ledger(gw_cfg.ledger_path, gw_cfg.timezone, 1000, 10_000, "claude-opus-5-5").sent_since(
        datetime(2026, 10, 20, tzinfo=timezone.utc))
    assert [s["channel"] for s in sent] == ["check"] and sent[0]["book_id"] is None


def _check_with(gw_cfg, monkeypatch, reply):
    monkeypatch.setattr(cli, "load_config", lambda: gw_cfg)
    monkeypatch.setattr(cli, "api_key", lambda cfg: "test-key-not-real")
    fake = FakeAnthropic(lambda b, n: reply)
    with serve_in_thread(fake.app()) as url:
        real = anthropic.Anthropic
        monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: real(**{**kw, "base_url": url, "max_retries": 0}))
        return runner.invoke(cli.app, ["check"])


def test_check_says_what_anthropic_rejected(gw_cfg, monkeypatch):
    r = _check_with(gw_cfg, monkeypatch, Reply([], status=400, error_type="invalid_request_error",
                                              error_message="max_tokens: must be positive"))
    assert r.exit_code == 1
    assert "Anthropic didn't answer: BadRequestError: max_tokens: must be positive" in r.output, r.output


def test_check_without_a_message_keeps_the_old_wording(gw_cfg, monkeypatch):
    r = _check_with(gw_cfg, monkeypatch, Reply([], status=400, error_body="nope"))
    assert r.exit_code == 1 and "Anthropic didn't answer: BadRequestError.\n" in r.output, r.output


def test_bench_asks_before_spending(gw_cfg, monkeypatch):
    from steward_gateway.evals import rig as R
    monkeypatch.setattr(cli, "load_config", lambda: gw_cfg)
    monkeypatch.setattr(cli, "api_key", lambda cfg: "test-key-not-real")
    monkeypatch.setattr(R, "demo_rig", lambda *a, **k: (_ for _ in ()).throw(AssertionError("nothing may be sent")))
    r = runner.invoke(cli.app, ["bench"], input="n\n")
    assert r.exit_code == 1 and "about $2" in r.output


KEY = "sk-ant-api03-" + "Ab9_" * 10


def test_set_key_writes_a_private_env_file_and_never_prints_the_key(gw_cfg, monkeypatch):
    monkeypatch.setattr(cli, "load_config", lambda: gw_cfg)
    r = runner.invoke(cli.app, ["set-key"], input=KEY + "\n")
    assert r.exit_code == 0 and KEY not in r.output and "steward-gateway check" in r.output
    assert api_key(gw_cfg) == KEY and stat.S_IMODE(gw_cfg.env_path.stat().st_mode) == 0o600


@pytest.mark.parametrize("pasted", ["  {k}\r\n", "ANTHROPIC_API_KEY={k}", 'ANTHROPIC_API_KEY="{k}"', "'{k}'"])
def test_set_key_cleans_a_pasted_line_and_refuses_anything_else_unechoed(gw_cfg, monkeypatch, pasted):
    monkeypatch.setattr(cli, "load_config", lambda: gw_cfg)
    r = runner.invoke(cli.app, ["set-key"], input=pasted.format(k=KEY) + "\n")
    assert r.exit_code == 0 and api_key(gw_cfg) == KEY
    gw_cfg.env_path.unlink()
    for bad in ("", "sk ant with spaces", "5e" * 32 + "; rm", "x" * 600):
        r = runner.invoke(cli.app, ["set-key"], input=bad + "\n")
        assert r.exit_code == 1 and not gw_cfg.env_path.exists()
        assert (not bad or bad not in r.output) and "rm" not in r.output.replace("Paste", "")


def test_set_key_keeps_the_other_lines(gw_cfg, monkeypatch):
    monkeypatch.setattr(cli, "load_config", lambda: gw_cfg)
    gw_cfg.env_path.write_text("# note\nOTHER=1\nANTHROPIC_API_KEY=old\n")
    os.chmod(gw_cfg.env_path, 0o600)
    assert runner.invoke(cli.app, ["set-key"], input=KEY + "\n").exit_code == 0
    assert gw_cfg.env_path.read_text() == f"# note\nOTHER=1\nANTHROPIC_API_KEY={KEY}\n"


def test_set_key_refuses_an_env_file_others_can_read(gw_cfg, monkeypatch):
    monkeypatch.setattr(cli, "load_config", lambda: gw_cfg)
    gw_cfg.env_path.write_text("OTHER=1\n")
    os.chmod(gw_cfg.env_path, 0o644)
    r = runner.invoke(cli.app, ["set-key"], input=KEY + "\n")
    assert r.exit_code == 1 and "chmod 600" in r.output and gw_cfg.env_path.read_text() == "OTHER=1\n"


CRASH = """
import sys
from steward_gateway.cli import app
if sys.argv[1] == "show":                         # the control; "app" runs the gateway's own setting
    app.pretty_exceptions_show_locals = True

@app.command("crash", hidden=True)
def crash():
    held = "".join(reversed("d1c4-YEK-LACOL"))   # reversed, so the source line the traceback shows doesn't spell it
    raise RuntimeError("crash")

app(["crash"], prog_name="steward-gateway")
"""


def test_every_console_script_turns_off_locals_in_tracebacks():
    """Each of pyproject's console scripts is a Typer app with pretty_exceptions_show_locals off, so a crash prints no
    frame's locals (an API key, a question, a book's rows). Read from pyproject, so a new script is covered."""
    import importlib
    import tomllib
    from pathlib import Path

    scripts = tomllib.loads((Path(__file__).resolve().parents[2] / "pyproject.toml").read_text())["project"]["scripts"]
    assert set(scripts) == {"steward", "steward-gateway"}
    for name, target in scripts.items():
        module, attr = target.split(":")
        assert getattr(importlib.import_module(module), attr).pretty_exceptions_show_locals is False, name


def test_a_gateway_crash_prints_its_traceback_without_the_locals():
    """The gateway's real app, with a command that raises while a local holds a secret: the traceback names the error
    and not the local's value. The same crash with locals on prints the value, so the check would notice a leak."""
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    env = {k: v for k, v in os.environ.items() if k != "_TYPER_STANDARD_TRACEBACK"}
    env["PYTHONPATH"] = os.pathsep.join(p for p in (str(root / "src"), env.get("PYTHONPATH")) if p)
    hide, show = (subprocess.run([sys.executable, "-c", CRASH, mode], env=env, capture_output=True, text=True, cwd=root)
                  for mode in ("app", "show"))
    assert hide.returncode != 0 and "RuntimeError" in hide.stderr and "LOCAL-KEY-4c1d" not in hide.stderr, hide.stderr
    assert "LOCAL-KEY-4c1d" in show.stderr, show.stderr[-2000:]


def _one_json_line(r):
    assert r.output.count("\n") == 1 and r.output.endswith("\n"), r.output
    return json.loads(r.output)


def test_pair_json_prints_one_code_in_the_pairing_alphabet_and_arms_it(gw_cfg, monkeypatch):
    from steward_gateway import pairing
    monkeypatch.setattr(cli, "load_config", lambda: gw_cfg)
    r = runner.invoke(cli.app, ["pair", "--json"])
    d = _one_json_line(r)
    assert r.exit_code == 0 and set(d) == {"code", "minutes"} and d["minutes"] == 10
    assert re.fullmatch(r"[A-HJKMNP-Z2-9]{3}-[A-HJKMNP-Z2-9]{3}", d["code"])
    assert pairing.waiting(gw_cfg, datetime(2000, 1, 1, tzinfo=timezone.utc))
    assert not pairing.waiting(gw_cfg, datetime(2200, 1, 1, tzinfo=timezone.utc))


def test_pair_json_with_a_code_is_refused_with_no_output_and_arms_nothing(gw_cfg, monkeypatch):
    monkeypatch.setattr(cli, "load_config", lambda: gw_cfg)
    r = runner.invoke(cli.app, ["pair", "--json", "ABCD-EFGH-JKMN-PQRS"])
    assert r.exit_code == 2 and r.output == "" and not gw_cfg.pending_pair_path.exists()


@pytest.mark.parametrize("reply, out", [
    (Reply([]), {"ok": True}),
    (Reply([], status=401, error_type="authentication_error", error_message="invalid x-api-key sk-secret-text"),
     {"ok": False, "why": "refused"}),
    (Reply([], status=500, error_message="boom sk-secret-text"), {"ok": False, "why": "no_answer"}),
    (Reply([], status=400, error_type="invalid_request_error",
           error_message="Your Credit Balance is too low to access the Anthropic API. sk-secret-text"),
     {"ok": False, "why": "billing"}),
    (Reply([], status=400, error_type="invalid_request_error", error_message="max_tokens must be positive sk-secret-text"),
     {"ok": False, "why": "no_answer"})])
def test_check_json_says_only_whether_the_key_works(gw_cfg, monkeypatch, reply, out):
    monkeypatch.setattr(cli, "load_config", lambda: gw_cfg)
    monkeypatch.setattr(cli, "api_key", lambda cfg: "test-key-not-real")
    fake = FakeAnthropic(lambda b, n: reply)
    with serve_in_thread(fake.app()) as url:
        real = anthropic.Anthropic
        monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: real(**{**kw, "base_url": url, "max_retries": 0}))
        r = runner.invoke(cli.app, ["check", "--json"])
    assert _one_json_line(r) == out and r.exit_code == (0 if out["ok"] else 1)
    assert "test-key-not-real" not in r.output and "sk-secret-text" not in r.output


def test_check_without_json_says_an_account_with_no_credits_has_none(gw_cfg, monkeypatch):
    monkeypatch.setattr(cli, "load_config", lambda: gw_cfg)
    monkeypatch.setattr(cli, "api_key", lambda cfg: "test-key-not-real")
    fake = FakeAnthropic(lambda b, n: Reply([], status=400, error_type="invalid_request_error",
                                             error_message="Your credit balance is too low."))
    with serve_in_thread(fake.app()) as url:
        real = anthropic.Anthropic
        monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: real(**{**kw, "base_url": url, "max_retries": 0}))
        r = runner.invoke(cli.app, ["check"])
    assert r.exit_code == 1 and r.output.strip() == \
        "Anthropic says this account has no credits yet. Add some in its Console."


def test_check_json_with_no_key_or_a_key_file_others_can_read_says_no_key(gw_cfg, monkeypatch):
    monkeypatch.setattr(cli, "load_config", lambda: gw_cfg)
    r = runner.invoke(cli.app, ["check", "--json"])
    assert _one_json_line(r) == {"ok": False, "why": "no_key"} and r.exit_code == 1
    gw_cfg.env_path.write_text(f"ANTHROPIC_API_KEY={KEY}\n")
    os.chmod(gw_cfg.env_path, 0o644)
    r = runner.invoke(cli.app, ["check", "--json"])
    assert _one_json_line(r) == {"ok": False, "why": "no_key"} and KEY not in r.output


def test_remove_key_drops_only_the_key_line(gw_cfg, monkeypatch):
    monkeypatch.setattr(cli, "load_config", lambda: gw_cfg)
    gw_cfg.env_path.write_text(f"# note\nOTHER=1\nANTHROPIC_API_KEY={KEY}\n")
    os.chmod(gw_cfg.env_path, 0o600)
    r = runner.invoke(cli.app, ["remove-key", "--json"])
    assert _one_json_line(r) == {"removed": True} and r.exit_code == 0 and KEY not in r.output
    assert gw_cfg.env_path.read_text() == "# note\nOTHER=1\n"
    assert stat.S_IMODE(gw_cfg.env_path.stat().st_mode) == 0o600
    assert _one_json_line(runner.invoke(cli.app, ["remove-key", "--json"])) == {"removed": False}


def test_set_key_from_a_pipe_never_prints_the_key_even_when_it_is_refused(gw_cfg, monkeypatch):
    monkeypatch.setattr(cli, "load_config", lambda: gw_cfg)
    good = runner.invoke(cli.app, ["set-key"], input=KEY + "\n")
    assert good.exit_code == 0 and KEY not in good.output and KEY not in repr(good.exception)
    bad_key = "sk-ant-" + "Z9" * 5 + " spaced out"
    bad = runner.invoke(cli.app, ["set-key"], input=bad_key + "\n")
    assert bad.exit_code == 1 and bad_key not in bad.output and "Z9Z9" not in bad.output
    assert "Z9Z9" not in repr(bad.exception)


def test_status_json_is_one_line_and_holds_no_values(gw_cfg, monkeypatch):
    from steward_gateway import window
    monkeypatch.setattr(cli, "load_config", lambda: gw_cfg)
    monkeypatch.setattr(window, "_listed", lambda cfg, http: None)
    gw_cfg.env_path.write_text(f"ANTHROPIC_API_KEY={KEY}\n")
    os.chmod(gw_cfg.env_path, 0o600)
    r = runner.invoke(cli.app, ["status", "--json"])
    d = _one_json_line(r)
    assert r.exit_code == 0 and d["key"] is True and d["ollama"]["answering"] is False and KEY not in r.output


def test_every_window_command_prints_exactly_one_json_line(gw_cfg, monkeypatch):
    from steward_gateway import window
    monkeypatch.setattr(cli, "load_config", lambda: gw_cfg)
    monkeypatch.setattr(window, "_listed", lambda cfg, http: None)
    for args in (["status", "--json"], ["pair", "--json"], ["check", "--json"], ["remove-key", "--json"]):
        r = runner.invoke(cli.app, args)
        assert r.output.count("\n") == 1 and isinstance(json.loads(r.output), dict), (args, r.output)


def test_the_pull_commands_print_one_json_line_and_exit_by_the_result(gw_cfg, monkeypatch):
    from steward_gateway import window
    monkeypatch.setattr(cli, "load_config", lambda: gw_cfg)
    monkeypatch.setattr(window, "ollama_app", lambda: {"answering": False, "version": None})
    monkeypatch.setattr(window, "pull", lambda cfg, which: {"ok": which == "sorting", "why": None})
    r = runner.invoke(cli.app, ["ollama-app", "--json"])
    assert _one_json_line(r) == {"answering": False, "version": None} and r.exit_code == 0
    assert runner.invoke(cli.app, ["pull", "sorting", "--json"]).exit_code == 0
    r = runner.invoke(cli.app, ["pull", "scans", "--json"])
    assert r.exit_code == 1 and json.loads(r.output) == {"ok": False, "why": None}
    assert runner.invoke(cli.app, ["pull", "everything", "--json"]).exit_code == 2
    r = runner.invoke(cli.app, ["pull-status", "--json"])
    assert _one_json_line(r) == {"state": "none"}
    r = runner.invoke(cli.app, ["pull-cancel"])
    assert r.exit_code == 0 and r.output == "{}\n" and (gw_cfg.state_dir / "pull-cancel").exists()
