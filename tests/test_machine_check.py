"""The machine check's contract (simple install, "This computer"): the route says not measured until real data exists,
and the server's types stay in step with the web contract that project 3's manager fills."""
import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from steward.cli import app as cli_app
from steward.services.machine_check import ENV, FOUR, NOT_MEASURED, PACES, Facts, MachineCheck, PaceRow, row_problem
from steward_manager import contract
from tests.factories import make_person

CONTRACT = Path(__file__).resolve().parents[1] / "web/src/ui/machineCheck/contract.ts"
PW = "pw-one-two-3"


def signed_in(app, username: str) -> TestClient:
    c = TestClient(app, base_url="http://localhost")
    assert c.post("/api/auth/login", json={"username": username, "password": PW}).status_code == 200
    kept = dict(c.cookies.items())
    c.cookies.clear()
    for name, value in kept.items():
        c.cookies.set(name, value)     # without Secure, so httpx sends them over http as a browser on localhost does
    return c


@pytest.fixture
def people(client, books, ddb, ours):
    make_person(ddb, "alex", [(ours.id, "manager")])
    make_person(ddb, "kit", [(ours.id, "viewer")])


@pytest.fixture
def runner(settings):
    return CliRunner()


@pytest.fixture
def manager_client(app, people):
    return signed_in(app, "alex")


CHECK = {"state": "measured", "rows": [
    {"feature": "Steward", "pace": "brisk", "number_text": "Pages in 0.2 s", "basis": {"kind": "measured", "at": "2026-11-23T10:00:00+00:00"}},
    {"feature": "Ask", "pace": "later", "number_text": ""}],
    "facts": {"memory_gb": 7.8, "cpus": 8, "disk_free_gb": 120.5, "laptop": True, "gpu": None}}


def test_the_route_says_not_measured_until_real_data_exists(app, people):
    r = signed_in(app, "alex").get("/api/machine-check")
    assert r.status_code == 200
    assert r.json() == NOT_MEASURED == {"state": "not_measured", "rows": []}
    assert signed_in(app, "kit").get("/api/machine-check").status_code == 404


def test_the_contract_matches_the_web_one():
    ts = CONTRACT.read_text()
    pace = re.search(r"export type Pace = ([^;]+);", ts).group(1)
    assert tuple(re.findall(r"'(\w+)'", pace)) == PACES
    row = re.search(r"export type PaceRow = \{(.+?)\};", ts, re.S).group(1)
    web_keys = set(re.findall(r"(?:^|;)\s*(\w+)\??:", row))
    assert web_keys == set(PaceRow.__annotations__)
    facts = re.search(r"export type Facts = \{(.+?)\};", ts, re.S).group(1)
    assert set(re.findall(r"(?:^|;)\s*(\w+)\??:", facts)) == set(Facts.__annotations__)


def test_the_three_contracts_agree():
    """Steward's contract, the web one (above) and the manager's own copy, which may not import Steward's."""
    assert contract.PACES == PACES and contract.FOUR == FOUR
    for ours, theirs in ((contract.PaceRow, PaceRow), (contract.Facts, Facts), (contract.MachineCheck, MachineCheck)):
        assert set(ours.__annotations__) == set(theirs.__annotations__)
    bases = [None, {"kind": "estimate"}, {"kind": "measured", "at": "2026-11-25T09:30:00Z"}]
    for pace in PACES:
        for basis in bases:
            for needs in (None, "", "Needs a graphics card"):
                row = {"feature": "A", "pace": pace, "number_text": ""} | ({"basis": basis} if basis else {}) \
                    | ({"needs_text": needs} if needs is not None else {})
                assert contract.row_problem(row) == row_problem(row), row


def test_a_row_without_its_basis_or_its_need_is_a_problem():
    est = {"kind": "estimate"}
    assert row_problem({"feature": "A", "pace": "swift", "number_text": "1 s"}) == "no_basis"
    assert row_problem({"feature": "A", "pace": "swift", "number_text": "1 s", "basis": est}) is None
    assert row_problem({"feature": "A", "pace": "cannot", "number_text": ""}) == "no_needs"
    assert row_problem({"feature": "A", "pace": "cannot", "number_text": "", "needs_text": "Needs a graphics card"}) is None
    assert row_problem({"feature": "A", "pace": "later", "number_text": ""}) is None


def test_save_stores_a_check_and_the_route_returns_it(runner, manager_client, monkeypatch):
    monkeypatch.setenv(ENV, json.dumps(CHECK))
    r = runner.invoke(cli_app, ["machine-check", "save"])
    assert r.exit_code == 0 and "Machine check saved." in r.output
    got = manager_client.get("/api/machine-check").json()
    assert got["rows"] == CHECK["rows"] and got["facts"] == CHECK["facts"] and "checked_at" in got


@pytest.mark.parametrize("bad", [
    {**CHECK, "extra": 1}, {**CHECK, "state": "graded"},
    {**CHECK, "rows": [{"feature": "Steward", "pace": "swift", "number_text": "x"}]},          # no basis
    {**CHECK, "rows": [{"feature": "", "pace": "later", "number_text": ""}]},
    {**CHECK, "rows": [{"feature": "A", "pace": "later", "number_text": "x" * 81}]},
    {**CHECK, "rows": [{"feature": "A", "pace": "later", "number_text": "", "extra": 1}]},
    {**CHECK, "rows": [{"feature": "A", "pace": "swift", "number_text": "", "basis": {"kind": "measured", "at": "soon"}}]},
    {**CHECK, "facts": {**CHECK["facts"], "memory_gb": -1}},
    {**CHECK, "facts": {**CHECK["facts"], "memory_gb": float("inf")}},
    {**CHECK, "facts": {**CHECK["facts"], "cpus": "8"}},
    {**CHECK, "facts": {**CHECK["facts"], "cpus": 10**400}},
    {**CHECK, "facts": {**CHECK["facts"], "memory_gb": 10**400}},
    {**CHECK, "facts": {**CHECK["facts"], "extra": 1}},
    {**CHECK, "checked_at": "2026-01-01T00:00:00+00:00"},
    {**CHECK, "rows": CHECK["rows"] * 7}])                                                     # 14 rows
def test_save_refuses_a_bad_check_and_stores_nothing(runner, manager_client, monkeypatch, bad):
    monkeypatch.setenv(ENV, json.dumps(bad))
    r = runner.invoke(cli_app, ["machine-check", "save"])
    assert r.exit_code == 1 and len(r.output.strip().splitlines()) == 1
    assert manager_client.get("/api/machine-check").json() == NOT_MEASURED


def test_save_refuses_json_over_16_kb_and_unreadable_json(runner, manager_client, monkeypatch):
    for raw in ("x" * 20000, "{not json"):
        monkeypatch.setenv(ENV, raw)
        r = runner.invoke(cli_app, ["machine-check", "save"])
        assert r.exit_code == 1 and len(r.output.strip().splitlines()) == 1
    assert manager_client.get("/api/machine-check").json() == NOT_MEASURED


def test_save_takes_its_payload_from_the_environment_only(runner, monkeypatch):
    monkeypatch.delenv(ENV, raising=False)
    assert runner.invoke(cli_app, ["machine-check", "save", json.dumps(CHECK)]).exit_code != 0
    assert runner.invoke(cli_app, ["machine-check", "save"]).exit_code == 1
