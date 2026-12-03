"""The window never takes, keeps or names a spare key (simple install 3c's Global Constraints): the key is typed into
Steward's own first run, reached by the one-time setup link. No route of this window reads one, nothing it writes holds
one, and no code of the manager's names the key file or a spare key. An odd body to any write route is refused or
ignored, and the key in it comes back nowhere."""
import ast
import json
import re
from pathlib import Path

from fastapi.routing import APIRoute

from steward_manager import update
from tests.manager_fakes import RestoreWorld, restore_new_answers
from tests.test_manager_no_auth_key import _docstrings

SENTINEL = "ab12" * 16
MANAGER = Path(__file__).resolve().parents[1] / "src" / "steward_manager"
WRITES = {"POST", "PUT", "DELETE", "PATCH"}
WORD = re.compile(r"(?<![a-z])spare(?![a-z])|steward\.key", re.IGNORECASE)


def _write_routes(app) -> list[tuple[str, str]]:
    return sorted((m, r.path) for r in app.routes if isinstance(r, APIRoute) for m in r.methods & WRITES)


def _filled(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "20261124-101500", path)


def test_the_window_takes_no_key_and_keeps_none(tmp_path):
    world = RestoreWorld(tmp_path)
    restore_new_answers(world)
    routes = _write_routes(world.client.app)
    assert ("PUT", "/api/restore-from") in routes and ("POST", "/api/restore-from/link") in routes
    for method, path in routes:
        r = world.client.request(method, _filled(path), headers=world.write_headers,
                                 json={"key": SENTINEL, "path": "/home/alex/b"})
        assert SENTINEL not in r.text, (method, path)
    r = world.client.put("/api/restore-from", headers=world.write_headers,
                         json={"path": "/home/alex/b", "key": SENTINEL})
    assert r.status_code == 422 and SENTINEL not in r.text
    sent = b"".join(q.content for q in world.docker.requests).decode("utf-8", "replace")
    assert SENTINEL not in world.state_text() and SENTINEL not in sent
    assert SENTINEL not in json.dumps([e["env"] for e in world.docker.execs], default=str)
    assert SENTINEL not in json.dumps([str(c) for c in world.compose.calls + [p for p in world.compose.profiles]])
    world.docker.close()


def _mentions(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(), str(path))
    skip = _docstrings(tree)
    hits = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skip:
            text = node.value
        elif isinstance(node, ast.Name):
            text = node.id
        elif isinstance(node, ast.Attribute):
            text = node.attr
        elif isinstance(node, ast.arg):
            text = node.arg
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            text = node.name
        elif isinstance(node, ast.alias):
            text = node.name
        else:
            continue
        if WORD.search(text):
            hits.append(f"{path.name}:{node.lineno}: {text!r}")
    return hits


def test_the_manager_never_names_the_key_file_or_a_spare_key():
    files = sorted(MANAGER.rglob("*.py"))
    assert files, "the manager's code wasn't found"
    hits = [h for f in files for h in _mentions(f)]
    # The one place the key file is named: where the manager's own install keeps its key, for a runner's setting.
    allowed = [h for h in hits if h.startswith("update.py:") and "steward.key" in h]
    assert len(allowed) == 1 and _lines_of_own_paths(allowed[0]), hits
    assert [h for h in hits if h not in allowed] == [], "the window must not name the key file or a spare key"


def _lines_of_own_paths(hit: str) -> bool:
    """The hit is inside update.own_paths."""
    tree = ast.parse((MANAGER / "update.py").read_text())
    func = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == update.own_paths.__name__)
    line = int(hit.split(":")[1])
    return func.lineno <= line <= func.end_lineno


def test_the_scan_sees_a_mention_and_skips_docstrings(tmp_path):
    probe = tmp_path / "probe.py"
    probe.write_text('"""A spare key in a docstring is fine."""\nKEY = "/data/steward.key"\n'
                     'def spare_key(x):\n    """Nor here: spare."""\n    return x\nOK = "transparency"\n')
    assert sorted(_mentions(probe)) == ["probe.py:2: '/data/steward.key'", "probe.py:3: 'spare_key'"]
