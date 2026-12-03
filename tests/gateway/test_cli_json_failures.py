"""Every command the setup window runs with --json prints exactly one line of JSON, whatever fails underneath (the
security review's class D): a config that can't be read, a key file others can read, a file that can't be written, a
spent cap, any other crash. The line is a fixed word, never an error's text, and no key reaches stdout or stderr."""
import json

import pytest
from typer.testing import CliRunner

from steward_gateway import cli, secrets, window
from steward_gateway.config import ConfigError
from steward_gateway.ledger import CapReached
from steward_gateway.secrets import SecretFileError

runner = CliRunner()
KEY = "test-key-" + "Q7r8" * 12
# Each window command and where its work is done, to inject a failure there.
COMMANDS = {
    "status": (["status", "--json"], (window, "status")),
    "ollama-app": (["ollama-app", "--json"], (window, "ollama_app")),
    "pull": (["pull", "sorting", "--json"], (window, "pull")),
    "pull-status": (["pull-status", "--json"], (window, "pull_status")),
    "pull-cancel": (["pull-cancel"], (window, "pull_cancel")),
    "remove-key": (["remove-key", "--json"], (secrets, "remove_api_key")),
    "check": (["check", "--json"], (cli, "check_key")),
    "pair": (["pair", "--json"], (cli, "arm")),
}
FAILURES = {
    "config": lambda: ConfigError(f"gateway.env line ANTHROPIC_API_KEY={KEY} is bad"),
    "secret_file": lambda: SecretFileError(f"gateway.env holding {KEY} can be read by others"),
    "os": lambda: OSError(28, f"No space left writing {KEY}"),
    "crash": lambda: RuntimeError(f"something broke near {KEY}"),
    "cap": lambda: CapReached(),
}


@pytest.fixture
def setup(gw_cfg, monkeypatch):
    monkeypatch.setattr(cli, "load_config", lambda: gw_cfg)
    monkeypatch.setattr(window, "_listed", lambda cfg, http: None)
    monkeypatch.setattr(cli, "api_key", lambda cfg: KEY)
    return gw_cfg


@pytest.mark.parametrize("failure", sorted(FAILURES))
@pytest.mark.parametrize("command", sorted(COMMANDS))
def test_a_window_command_prints_one_json_line_with_a_fixed_word_whatever_fails(setup, monkeypatch, command, failure):
    args, (module, name) = COMMANDS[command]
    if (command, failure) == ("ollama-app", "config"):
        pytest.skip("ollama-app reads no config: it asks Ollama's own app alone")

    def fail(*_a, **_kw):
        raise FAILURES[failure]()
    if failure == "config":
        monkeypatch.setattr(cli, "load_config", fail)
    else:
        monkeypatch.setattr(module, name, fail)
    r = runner.invoke(cli.app, args)
    out = r.stdout
    assert out.count("\n") == 1 and out.endswith("\n"), (command, failure, out)
    answer = json.loads(out)
    assert isinstance(answer, dict) and r.exit_code == 1, (command, failure, out)
    assert KEY not in out and KEY not in r.stderr and KEY not in repr(r.exception)
    if command == "check":
        assert answer == {"ok": False, "why": {"config": "config", "secret_file": "no_key", "cap": "cap_spent"}
                          .get(failure, "failed")}
    else:
        assert answer == {"error": {"config": "config", "secret_file": "secret_file"}.get(failure, "failed")}


def test_a_spent_cap_reads_as_spent_not_as_anthropic_not_answering(setup, monkeypatch):
    def spent(*_a, **_kw):
        raise CapReached()
    monkeypatch.setattr(cli, "check_key", spent)
    r = runner.invoke(cli.app, ["check", "--json"])
    assert json.loads(r.stdout) == {"ok": False, "why": "cap_spent"} and r.exit_code == 1


def test_the_api_key_read_failing_in_check_is_no_key(setup, monkeypatch):
    def unreadable(cfg):
        raise SecretFileError(f"others can read {KEY}")
    monkeypatch.setattr(cli, "api_key", unreadable)
    r = runner.invoke(cli.app, ["check", "--json"])
    assert json.loads(r.stdout) == {"ok": False, "why": "no_key"} and KEY not in r.stdout + r.stderr
