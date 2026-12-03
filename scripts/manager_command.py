"""The one line a friend pastes to start Steward's setup window, for each shell: src/steward_manager/pasted.py's, handed
on here for the release notes (scripts/release_notes.py) and the install guide's test. Standard library only, so
release.yml runs it with the runner's own python3; pasted.py is loaded by path, not imported, because the workflow runs
with -I and without the package installed.
"""
import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "steward_manager_pasted", Path(__file__).resolve().parents[1] / "src" / "steward_manager" / "pasted.py")
pasted = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pasted)

IMAGE, SOCKET, line = pasted.IMAGE, pasted.SOCKET, pasted.line
