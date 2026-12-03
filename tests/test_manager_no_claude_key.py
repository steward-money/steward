"""The manager passes the Claude key on and never keeps or names it (simple install 6's Global Constraints): it never
names the gateway's key setting or the file that holds it, and the functions that hold the key call nothing that
writes a file or a log. This fails if any string or name in the manager's code, docstrings aside, mentions them."""
import ast
from pathlib import Path

from tests.test_manager_no_auth_key import _docstrings

MANAGER = Path(__file__).resolve().parents[1] / "src" / "steward_manager"
WORDS = ("anthropic", "gateway.env", "sk-ant")
# The functions the key passes through, by file.
HOLDERS = {"ask.py": ("give_key", "key_from_body"), "server.py": ("ask_key",)}
WRITERS = frozenset({"_write", "write_install", "write_project", "write_override", "write_text", "write_bytes",
                     "print", "open"})
LOG_CALLS = frozenset({"debug", "info", "warning", "warn", "error", "exception", "critical", "log"})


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
        elif isinstance(node, ast.alias):
            text = node.name
        else:
            continue
        if any(w in text.lower() for w in WORDS):
            hits.append(f"{path.relative_to(root)}:{node.lineno}: {text!r}")
    return hits


def _called(func: ast.AST) -> set[str]:
    """Every name a function calls: f(), x.f(), and the module a call is made on (logging.info is logging and info)."""
    names = set()
    for node in ast.walk(func):
        if isinstance(node, ast.Call):
            f = node.func
            while isinstance(f, ast.Attribute):
                names.add(f.attr)
                f = f.value
            if isinstance(f, ast.Name):
                names.add(f.id)
    return names


def _function(tree: ast.AST, name: str) -> ast.AST | None:
    return next((n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                 and n.name == name), None)


def _writes_or_logs(path: Path, names: tuple[str, ...]) -> list[str]:
    tree = ast.parse(path.read_text(), str(path))
    hits = []
    for name in names:
        func = _function(tree, name)
        assert func is not None, f"{name} wasn't found in {path.name}"
        bad = {c for c in _called(func) if c in WRITERS or c in LOG_CALLS or "log" in c.lower()}
        hits.extend(f"{path.name}:{name} calls {c}" for c in sorted(bad))
    return hits


def test_the_manager_never_names_the_keys_setting_or_its_file():
    files = sorted(MANAGER.rglob("*.py"))
    assert files, "the manager's code wasn't found"
    hits = [h for f in files for h in _mentions(f)]
    assert hits == [], "the manager must not name the gateway's key setting or its file:\n" + "\n".join(hits)


def test_the_function_that_holds_the_key_calls_nothing_that_writes_or_logs():
    hits = [h for file, names in HOLDERS.items() for h in _writes_or_logs(MANAGER / file, names)]
    assert hits == [], "the key must pass through without being written or logged:\n" + "\n".join(hits)


def test_the_scan_sees_a_mention_and_skips_docstrings(tmp_path):
    probe = tmp_path / "probe.py"
    probe.write_text('"""Anthropic and gateway.env in a docstring are fine."""\nimport anthropic\n'
                     'NAME = "ANTHROPIC_API_" + "KEY"\nsk = "sk-ant-x"\n'
                     'def f(path):\n    """Nor here: gateway.env."""\n    return path / "gateway.env"\n')
    assert sorted(_mentions(probe, tmp_path)) == ["probe.py:2: 'anthropic'", "probe.py:3: 'ANTHROPIC_API_'",
                                          "probe.py:4: 'sk-ant-x'", "probe.py:7: 'gateway.env'"]


def test_the_holder_scan_sees_a_write_or_a_log(tmp_path):
    probe = tmp_path / "probe.py"
    probe.write_text("import logging\nlog = logging.getLogger(__name__)\n"
                     "def give_key(key):\n    log.info('x')\n    print(key)\n"
                     "def key_from_body(raw):\n    write_install(raw)\n    return raw.decode()\n"
                     "def clean(raw):\n    return raw\n")
    assert _writes_or_logs(probe, ("give_key", "key_from_body", "clean")) == [
        "probe.py:give_key calls info", "probe.py:give_key calls log", "probe.py:give_key calls print",
        "probe.py:key_from_body calls write_install"]
