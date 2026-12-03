import os

import pytest

from steward_gateway.secrets import (BadKey, SecretFileError, api_key, clean_key, read_env_file, read_private,
                                     set_api_key, write_private)


def test_a_private_env_file_is_read(gw_cfg):
    write_private(gw_cfg.env_path, "# Steward gateway\nANTHROPIC_API_KEY=test-key-not-real\n")
    assert oct(gw_cfg.env_path.stat().st_mode & 0o777) == "0o600"
    assert read_env_file(gw_cfg.env_path) == {"ANTHROPIC_API_KEY": "test-key-not-real"}
    assert api_key(gw_cfg) == "test-key-not-real"


def test_no_env_file_means_no_key(gw_cfg):
    assert api_key(gw_cfg) is None


def test_an_env_file_others_can_read_is_refused(gw_cfg):
    gw_cfg.env_path.write_text("ANTHROPIC_API_KEY=test-key-not-real\n")
    os.chmod(gw_cfg.env_path, 0o644)
    with pytest.raises(SecretFileError, match="chmod 600"):
        api_key(gw_cfg)


def test_private_text_round_trips(gw_cfg):
    write_private(gw_cfg.token_path, "ab" * 32)
    assert read_private(gw_cfg.token_path) == "ab" * 32
    assert read_private(gw_cfg.config_dir / "missing") is None


def test_clean_key_refuses_without_quoting_the_input():
    with pytest.raises(BadKey) as e:
        clean_key("not a key; rm -rf")
    assert "rm" not in str(e.value)


def test_set_api_key_appends_when_there_is_no_file(gw_cfg):
    set_api_key(gw_cfg, "k" * 30)
    assert gw_cfg.env_path.read_text() == "ANTHROPIC_API_KEY=" + "k" * 30 + "\n"


NEW_KEY = "n" * 30


def test_set_api_key_collapses_duplicate_key_lines(gw_cfg):
    write_private(gw_cfg.env_path, "ANTHROPIC_API_KEY=old-one-aaaaaaaaaaaaaaaa\nA=1\nANTHROPIC_API_KEY=old-two-bbbbbbbbbbbbbbbb\n")
    set_api_key(gw_cfg, NEW_KEY)
    assert gw_cfg.env_path.read_text() == f"ANTHROPIC_API_KEY={NEW_KEY}\nA=1\n"
    assert api_key(gw_cfg) == NEW_KEY
    assert oct(gw_cfg.env_path.stat().st_mode & 0o777) == "0o600"


def test_set_api_key_replaces_a_line_with_spaces_around_the_equals(gw_cfg):
    write_private(gw_cfg.env_path, "ANTHROPIC_API_KEY = old-one-aaaaaaaaaaaaaaaa\n")
    set_api_key(gw_cfg, NEW_KEY)
    assert gw_cfg.env_path.read_text() == f"ANTHROPIC_API_KEY={NEW_KEY}\n"
    assert api_key(gw_cfg) == NEW_KEY


def test_set_api_key_keeps_comments_and_other_lines_in_order(gw_cfg):
    write_private(gw_cfg.env_path, "# top\nA=1\n  ANTHROPIC_API_KEY =old\n# mid\nB=2\nANTHROPIC_API_KEY=older\nC=3\n")
    set_api_key(gw_cfg, NEW_KEY)
    assert gw_cfg.env_path.read_text() == f"# top\nA=1\nANTHROPIC_API_KEY={NEW_KEY}\n# mid\nB=2\nC=3\n"


def test_remove_api_key_drops_every_key_line_and_keeps_the_rest(gw_cfg):
    from steward_gateway.secrets import remove_api_key
    gw_cfg.env_path.write_text("# note\nOTHER=1\nANTHROPIC_API_KEY=a\n# ANTHROPIC_API_KEY=kept\nANTHROPIC_API_KEY = b\n")
    os.chmod(gw_cfg.env_path, 0o600)
    assert remove_api_key(gw_cfg) is True
    assert gw_cfg.env_path.read_text() == "# note\nOTHER=1\n# ANTHROPIC_API_KEY=kept\n"
    assert oct(gw_cfg.env_path.stat().st_mode & 0o777) == "0o600"
    assert remove_api_key(gw_cfg) is False


def test_remove_api_key_with_no_file_is_false_and_makes_none(gw_cfg):
    from steward_gateway.secrets import remove_api_key
    assert remove_api_key(gw_cfg) is False and not gw_cfg.env_path.exists()
