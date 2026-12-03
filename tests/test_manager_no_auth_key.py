"""The manager never writes tailscale.env, never asks for a Tailscale auth key and never reads one (project 5's
Global Constraints): the sidecar signs in with the link from its logs. This fails if any string or name in the
manager's code, docstrings aside, mentions the file or the key."""
import ast
from pathlib import Path

MANAGER = Path(__file__).resolve().parents[1] / "src" / "steward_manager"
WORDS = ("tailscale.env", "ts_authkey", "authkey", "auth_key", "auth-key")


def _docstrings(tree: ast.AST) -> set[int]:
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                found.add(id(first.value))
    return found


def _mentions(path: Path, root: Path = MANAGER.parent) -> list[str]:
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
        else:
            continue
        if any(w in text.lower() for w in WORDS):
            hits.append(f"{path.relative_to(root)}:{node.lineno}: {text!r}")
    return hits


def test_the_manager_never_names_tailscale_env_or_an_auth_key():
    files = sorted(MANAGER.rglob("*.py"))
    assert files, "the manager's code wasn't found"
    hits = [h for f in files for h in _mentions(f)]
    assert hits == [], "the manager must not write tailscale.env or handle an auth key:\n" + "\n".join(hits)


def test_the_scan_sees_a_mention_and_skips_docstrings(tmp_path):
    probe = tmp_path / "probe.py"
    probe.write_text('"""tailscale.env in a docstring is fine."""\nKEY = "TS_AUTHKEY"\nauth_key = 1\n'
                     'def f(path):\n    """Nor here: tailscale.env."""\n    return path / "tailscale.env"\n')
    assert _mentions(probe, tmp_path) == ["probe.py:2: 'TS_AUTHKEY'", "probe.py:3: 'auth_key'",
                                          "probe.py:6: 'tailscale.env'"]
