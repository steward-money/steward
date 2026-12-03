import os

from steward.settings import Settings


def test_the_address_defaults_to_this_machine(monkeypatch, tmp_path):
    for k in [k for k in os.environ if k.startswith("STEWARD_")]:
        monkeypatch.delenv(k)
    s = Settings(_env_file=None, data_dir=tmp_path)
    assert s.base_url == "http://localhost:8420" and s.api_hosts >= {"localhost"}


def test_a_set_address_still_wins(monkeypatch, tmp_path):
    monkeypatch.setenv("STEWARD_BASE_URL", "https://steward.tail1234.ts.net")
    assert Settings(_env_file=None, data_dir=tmp_path).base_url == "https://steward.tail1234.ts.net"
