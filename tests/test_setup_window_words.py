"""Every sentence that names Steward's setup window says how to open it (project 8, Task 6).

The class: a person who closed the window (it closes itself when idle) reads "do this in the setup window" with no way to
get there. Each sentence lives in one constant; this scan finds every string literal that says "setup window" and fails
for one that is not in the table with the component that shows it beside SetupWindowHelp.
"""
import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

SHOWN_BY = {  # the constant -> the component that shows it with SetupWindowHelp beside it
    "ASK_FROM_WINDOW": "web/src/screens/ready/GatewayPanel.tsx",
    "KEY_FROM_WINDOW": "web/src/screens/ready/GatewayPanel.tsx",
    "NOT_WAITING_WINDOW": "web/src/screens/ready/PairForm.tsx",
    "NO_MATCH_LAST_WINDOW": "web/src/screens/ready/PairForm.tsx",
    "CODE_IN_WINDOW": "web/src/screens/ready/PairForm.tsx",
    "CHECK_AGAIN_IN_WINDOW": "web/src/screens/ready/Ready.tsx",
    "BACKUPS_INSIDE": "web/src/screens/ready/BackupsPanel.tsx",
    "IN_SETUP_WINDOW": "web/src/screens/welcome/People.tsx",
    "POINTER_LINE": "web/src/screens/welcome/PhonePointer.tsx",
    "LINK_GONE_MANAGED": "web/src/screens/setup/Setup.tsx",
    "NO_FOLDER_MANAGED": "web/src/screens/setup/Restore.tsx",
    "STOPPED_MANAGED": "web/src/screens/setup/Restore.tsx",
    "PHONE_OUT": "web/src/screens/home/InstallHealth.tsx",
    "PHONE_SOON": "web/src/screens/home/InstallHealth.tsx",
    "INSIDE_DOCKER": "web/src/screens/home/InstallHealth.tsx",
    "AGE": "web/src/screens/home/InstallHealth.tsx",
}
SOMEONE_ELSES = {"RESTORE_INTERRUPTED": "public #219 rewords it (src/steward/books/guard.py)"}

PHRASE = re.compile(r"setup window", re.I)
TS_LITERAL = re.compile(r"""'(?:\\.|[^'\\\n])*'|"(?:\\.|[^"\\\n])*"|`(?:\\.|[^`\\])*`""")
TS_BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.S)
TS_LINE_COMMENT = re.compile(r"(?m)(?:^|(?<=\s))//.*$")
TS_NAME = re.compile(r"(\w+)\s*(?::[^=\n]+)?=\s*\(?\s*$")


def _py_sentences(path: Path) -> dict[str, str]:
    tree = ast.parse(path.read_text())
    docstrings = set()
    parents = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[child] = node
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and ast.get_docstring(node, clean=False) is not None:
            docstrings.add(node.body[0].value)
    found = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and node not in docstrings and PHRASE.search(node.value):
            up = parents.get(node)
            if isinstance(up, ast.Assign) and isinstance(up.targets[0], ast.Name):
                name = up.targets[0].id
            elif isinstance(up, ast.AnnAssign) and isinstance(up.target, ast.Name):
                name = up.target.id
            else:
                name = f"<inline {path.name}:{node.lineno}>"
            found[name] = str(path)
    return found


def _ts_sentences(path: Path) -> dict[str, str]:
    code = TS_LINE_COMMENT.sub("", TS_BLOCK_COMMENT.sub("", path.read_text()))
    found = {}
    for m in TS_LITERAL.finditer(code):
        if not PHRASE.search(m.group(0)):
            continue
        before = code[: m.start()].rsplit("\n", 1)[-1]
        named = TS_NAME.search(before)
        found[named.group(1) if named else f"<inline {path.name}: {m.group(0)[:30]}>"] = str(path)
    return found


def window_sentences(py_root: Path, web_root: Path) -> dict[str, str]:
    """{constant name: file} of every non-test literal in the two trees that says "setup window"."""
    found: dict[str, str] = {}
    for p in sorted(py_root.rglob("*.py")):
        found |= _py_sentences(p)
    for p in sorted([*web_root.rglob("*.ts"), *web_root.rglob("*.tsx")]):
        if ".test." not in p.name:
            found |= _ts_sentences(p)
    return found


def test_every_sentence_that_names_the_setup_window_says_how_to_open_it():
    named = window_sentences(ROOT / "src/steward", ROOT / "web/src/screens")
    assert set(named) == set(SHOWN_BY) | set(SOMEONE_ELSES)
    for name, shown_in in SHOWN_BY.items():
        text = (ROOT / shown_in).read_text()
        assert "import { SetupWindowHelp }" in text and "<SetupWindowHelp" in text, name


def test_the_scan_finds_a_new_sentence(tmp_path):
    (tmp_path / "copy.ts").write_text("export const NEW_ONE = \"Do it in Steward's setup window.\";\n// the setup window, in a comment\n")
    (tmp_path / "copy.py").write_text('"""The setup window, in a docstring."""\nNEW_PY = "Open the Setup Window."\nOTHER = "nothing"\n')
    assert set(window_sentences(tmp_path, tmp_path)) == {"NEW_ONE", "NEW_PY"}


def test_steward_and_the_window_give_the_same_three_steps():
    def steps(rel: str, name: str) -> list[str]:
        body = re.search(rf"export const {name} = \[(.*?)\] as const", (ROOT / rel).read_text(), re.S).group(1)
        return [s[1:-1] for s in re.findall(r"'[^']*'|\"[^\"]*\"", body)]
    mine = steps("web/src/ui/setupWindowCopy.ts", "OPEN_STEPS")
    assert len(mine) == 3
    assert mine == steps("web/src/manager/copy.ts", "REOPEN_STEPS")
