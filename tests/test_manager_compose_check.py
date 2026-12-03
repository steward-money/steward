"""scripts/manager_compose_check.py on a fake run, so its argv and its verdict are held without Docker."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("manager_compose_check", ROOT / "scripts" / "manager_compose_check.py")
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)

SERVE = (ROOT / "deploy" / "tailscale" / "serve.json").read_bytes()


class Fake:
    def __init__(self):
        self.calls, self.stdout, self.returncode = [], b"", 0

    def __call__(self, cmd, **kw):
        self.calls.append(cmd)
        if "run" in cmd:
            return SimpleNamespace(returncode=self.returncode, stdout=self.stdout, stderr=b"")
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")


@pytest.fixture
def fake_run(tmp_path, monkeypatch):
    fake = Fake()
    shipped = tmp_path / "shipped"
    for rel in ("compose.yml", "tailscale/serve.json"):
        (shipped / rel).parent.mkdir(parents=True, exist_ok=True)
        (shipped / rel).write_bytes((ROOT / "deploy" / rel).read_bytes())
    monkeypatch.setattr(check, "SHIPPED", shipped)
    monkeypatch.setattr(check, "STATE", tmp_path / "state")
    (tmp_path / "state").mkdir()
    monkeypatch.setattr(check.subprocess, "run", fake)
    return fake


def test_it_reads_the_serve_config_from_inside_the_sidecar_with_the_bundled_compose(fake_run):
    fake_run.stdout = SERVE
    assert check.main() == 0
    run, down = fake_run.calls
    assert run[:2] == ["/usr/local/bin/docker-compose", "--project-name"] and run[-7:] == [
        "--rm", "--no-deps", "-T", "--entrypoint", "cat", "tailscale", "/config/serve.json"]
    assert down[-1] == "down" and "-v" not in down and "--volumes" not in down


@pytest.mark.parametrize("stdout", [b"", SERVE + b"x"])
def test_another_file_or_an_empty_one_fails(fake_run, stdout, capsys):
    fake_run.stdout = stdout
    assert check.main() == 1
    assert fake_run.calls[-1][-1] == "down"
    assert SERVE.decode()[:20] not in capsys.readouterr().out


def test_a_folder_where_the_file_should_be_fails(fake_run):
    fake_run.returncode, fake_run.stdout = 1, b""
    assert check.main() == 1
    assert fake_run.calls[-1][-1] == "down"


def test_ci_runs_it_for_the_manager_on_amd64_only():
    job = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    steps = [s for j in job["jobs"].values() for s in j.get("steps", [])
             if "manager_compose_check.py" in str(s.get("run", ""))]
    assert len(steps) == 1 and "matrix.name == 'manager'" in steps[0]["if"] and "linux/amd64" in steps[0]["if"]
    assert "docker.sock" in steps[0]["run"] and "volume rm steward-ci-state" in steps[0]["run"]
