"""Steward's side of the Claude key staying in the gateway (spec 12, row 6; P1, P14): Steward names the key's setting
only in the one line that shows a person where it goes, takes no key in any route, and adding Ask from the setup
window leaves no key in Steward's container, settings or files."""
import ast
import json
from pathlib import Path

from fastapi.routing import APIRoute, iter_route_contexts
from pydantic import BaseModel

from tests.manager_fakes import STEWARD_ID, AskWorld, project_config
from tests.waiting import wait_until

STEWARD = Path(__file__).resolve().parents[1] / "src" / "steward"
WORDS = ("ANTHROPIC", "sk-ant")
# The one place: services/ready.py's CLAUDE_KEY, made in pieces, and the line that shows it with an elided value.
ALLOWED_FILE = "services/ready.py"
KEY = "test-key-" + "A1b2" * 12


def _mentions(path: Path, root: Path = STEWARD) -> list[tuple[str, int, str]]:
    """(file, line, text) for each string or name that mentions the key's setting or a key's prefix, docstrings
    included."""
    tree = ast.parse(path.read_text(), str(path))
    hits = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            text = node.value
        elif isinstance(node, ast.Name):
            text = node.id
        elif isinstance(node, ast.Attribute):
            text = node.attr
        elif isinstance(node, ast.arg):
            text = node.arg
        else:
            continue
        if any(w in text for w in WORDS):
            hits.append((str(path.relative_to(root)), node.lineno, text))
    return hits


def _outside_the_display_line(hits, root: Path = STEWARD) -> list[str]:
    bad = []
    for file, line, text in hits:
        source = (root / file).read_text().splitlines()[line - 1]
        if file != ALLOWED_FILE or "CLAUDE_KEY" not in source:
            bad.append(f"{file}:{line}: {text!r}")
    return bad


def test_steward_names_the_key_only_in_the_one_line_that_shows_where_it_goes():
    files = sorted(STEWARD.rglob("*.py"))
    assert files, "Steward's code wasn't found"
    hits = [h for f in files for h in _mentions(f)]
    assert {f for f, _, _ in hits} == {ALLOWED_FILE}, "the display line is gone or moved"
    bad = _outside_the_display_line(hits)
    assert bad == [], "Steward must not name the Claude key outside ready.py's display line:\n" + "\n".join(bad)


def test_the_scan_sees_a_mention_anywhere_else(tmp_path):
    (tmp_path / "services").mkdir()
    (tmp_path / "services" / "ready.py").write_text('CLAUDE_KEY = "ANTHROPIC_API_" + "KEY"\nX = "sk-ant-1"\n')
    (tmp_path / "other.py").write_text('"""ANTHROPIC in a docstring counts too."""\n')
    hits = [h for f in sorted(tmp_path.rglob("*.py")) for h in _mentions(f, tmp_path)]
    assert _outside_the_display_line(hits, tmp_path) == ["other.py:1: 'ANTHROPIC in a docstring counts too.'",
                                                         "services/ready.py:2: 'sk-ant-1'"]


def _fields(model: type[BaseModel], seen: set) -> set[str]:
    """Every field name of a body model, its nested models' included."""
    if model in seen:
        return set()
    seen.add(model)
    names = set()
    for name, field in model.model_fields.items():
        names |= {name, field.alias or name}
        for t in (field.annotation, *getattr(field.annotation, "__args__", ())):
            if isinstance(t, type) and issubclass(t, BaseModel):
                names |= _fields(t, seen)
    return names


def _named_for_a_key(name: str) -> bool:
    n = name.lower().replace("-", "_")
    return "anthropic" in n or "claude_key" in n or "api_key" in n


def test_steward_has_no_route_whose_body_takes_a_key_for_claude(app):
    paths, fields = [], set()
    for rc in iter_route_contexts(app.routes):      # through included routers, as the isolation sweep lists them
        paths.append(rc.path)
        if isinstance(rc.original_route, APIRoute):
            for p in rc.dependant.body_params:
                fields.add(p.name)
                t = p.field_info.annotation
                for t in (t, *getattr(t, "__args__", ())):
                    if isinstance(t, type) and issubclass(t, BaseModel):
                        fields |= _fields(t, set())
    assert len(paths) > 50 and fields, "Steward's routes weren't found"
    assert [p for p in paths if _named_for_a_key(p)] == []
    assert sorted(f for f in fields if _named_for_a_key(f)) == []


def add_ask(world: AskWorld, key: str) -> None:
    """Ask turned on from the window and the key given, end to end on the fakes."""
    assert world.client.post("/api/ask/on", headers=world.write_headers).status_code == 202
    wait_until(lambda: not world.client.app.state.ask.running, "Ask to turn on")
    assert world.client.get("/api/ask").json()["phase"] == "key"
    r = world.client.post("/api/ask/key", headers=world.write_headers, json={"key": key})
    assert r.json() == {"saved": True, "checked": True}


def test_adding_ask_from_the_window_leaves_no_key_in_anything_of_stewards(tmp_path):
    world = AskWorld(tmp_path)
    try:
        add_ask(world, KEY)
        steward = [e for e in world.docker.execs if e["container"] == STEWARD_ID]
        assert steward, "Steward's health was never asked"
        assert KEY not in json.dumps(steward, default=str) and KEY not in world.env_text()
        assert KEY not in world.state_text()
        assert "gateway-config" not in json.dumps(project_config(world.state / "steward")["services"]["steward"])
        override = json.loads((world.state / "steward" / "compose.manager.yml").read_text())
        assert "gateway-config" not in json.dumps(override["services"]["steward"])
    finally:
        world.docker.close()
