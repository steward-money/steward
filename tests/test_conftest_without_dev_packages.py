"""tests/conftest.py loads where the dev packages aren't installed: arm64-eval.yml runs the redaction eval with pytest
inside the gateway image, which has none of them (0.2.0-rc.1: `No module named 'hypothesis'` stopped the eval)."""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# The dev group's packages the gateway image lacks (uv.lock, `--no-dev --group gateway --group models`); the eval
# installs only pytest and pytest-timeout into it.
NOT_IN_THE_IMAGE = ("hypothesis", "_hypothesis_pytestplugin", "_hypothesis_globals", "sortedcontainers", "xdist",
                    "execnet", "reportlab")
RUN = r'''
import importlib.abc, sys
BLOCKED = set(sys.argv[1].split(","))
class Block(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in BLOCKED:
            raise ModuleNotFoundError(f"No module named {name!r}", name=name)
sys.meta_path.insert(0, Block())
import pytest
sys.exit(pytest.main(sys.argv[2:]))
'''


def collect_the_eval(blocked):
    """pytest as arm64-eval.yml runs it, collecting only, with blocked unimportable and no plugin but pytest-timeout."""
    env = {**os.environ, "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
           "PYTHONPATH": os.pathsep.join(filter(None, [str(ROOT / "src"), os.environ.get("PYTHONPATH")]))}
    env.pop("STEWARD_HYPOTHESIS", None)
    return subprocess.run([sys.executable, "-c", RUN, ",".join(blocked), "-p", "pytest_timeout", "-q",
                           "-p", "no:cacheprovider", "-m", "models", "tests/gateway/test_models_eval.py",
                           "--collect-only"], cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)


def test_the_eval_collects_without_the_dev_packages():
    r = collect_the_eval(NOT_IN_THE_IMAGE)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "3 tests collected" in r.stdout


def test_a_missing_package_that_hypothesis_needs_still_fails():
    """Only hypothesis itself missing is waved through: a broken install isn't a reason to drop the profiles."""
    r = collect_the_eval(["sortedcontainers"])
    assert r.returncode != 0 and "sortedcontainers" in r.stdout + r.stderr


def test_with_hypothesis_the_steward_profile_is_loaded_as_before():
    from hypothesis import HealthCheck, settings

    if os.environ.get("STEWARD_HYPOTHESIS") == "explore":
        assert settings._current_profile == "explore"
        return
    assert settings._current_profile == "steward"
    s = settings.get_profile("steward")
    assert (s.max_examples, s.derandomize, s.deadline, s.database) == (200, True, None, None)
    assert s.suppress_health_check == (HealthCheck.too_slow,) or list(s.suppress_health_check) == [HealthCheck.too_slow]
    e = settings.get_profile("explore")
    assert (e.derandomize, e.deadline, e.database) == (False, None, None)
