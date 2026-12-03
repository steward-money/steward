"""What a setup window is: one rule, in engine.py, and every module that renames, removes or looks for a window uses
it (the security review's class A). A window has the window's label, one of its three names, and the manager's image
by digest from ghcr.io, or a bare local image ID (Docker lists one once the image's tag is gone) whose labels say the
image was built from Steward's repository. The modules that touch windows are found by reading the source."""
import re
from pathlib import Path

import pytest

import steward_manager
from steward_manager.engine import WINDOW_LABEL, WINDOW_NAMES, Container, is_window, window_release

MANAGER = "ghcr.io/steward-money/steward-manager"
DIGEST = "sha256:" + "0" * 64
SOURCE = {"org.opencontainers.image.source": "https://github.com/steward-money/steward"}
SRC = Path(steward_manager.__file__).parent


def _c(image: str, *, name: str = "steward-manager", labels: dict | None = None) -> Container:
    return Container(id="1" * 64, image=image, labels={WINDOW_LABEL: "v0.2.0"} if labels is None else labels,
                     state="exited", mounts=(), name=name)


@pytest.mark.parametrize("image, labels, ours", [
    (f"{MANAGER}@{DIGEST}", {WINDOW_LABEL: "v0.2.0"}, True),
    (f"{MANAGER}@{DIGEST}", {WINDOW_LABEL: "1"}, True),
    (f"{MANAGER}@{DIGEST}", {}, False),                                      # no label: not one the manager made
    (f"{MANAGER}@{DIGEST}", SOURCE, False),
    (f"{MANAGER}:0.2.0", {WINDOW_LABEL: "1"}, False),                        # a window is made by digest only
    (f"{MANAGER}:0.2.0@{DIGEST}", {WINDOW_LABEL: "1"}, False),
    (f"docker.io/someone/steward-manager@{DIGEST}", {WINDOW_LABEL: "1"}, False),     # another registry's look-alike
    (f"someone/steward-manager@{DIGEST}", {WINDOW_LABEL: "1"}, False),
    (f"x{MANAGER}@{DIGEST}", {WINDOW_LABEL: "1"}, False),
    (f"{MANAGER}@{DIGEST}0", {WINDOW_LABEL: "1"}, False),
    (f"{MANAGER}@sha256:" + "A" * 64, {WINDOW_LABEL: "1"}, False),
    (f"ghcr.io/steward-money/steward@{DIGEST}", {WINDOW_LABEL: "1"}, False),
    (f"{MANAGER}-x@{DIGEST}", {WINDOW_LABEL: "1"}, False),
    ("nginx:1.27", {WINDOW_LABEL: "1"}, False),
    (DIGEST, {WINDOW_LABEL: "v0.2.0"} | SOURCE, True),                       # the tag is gone: a bare image ID, ours
    (DIGEST, {WINDOW_LABEL: "v0.2.0"}, False),                               # a bare ID that says nothing of itself
    (DIGEST, {WINDOW_LABEL: "1", "org.opencontainers.image.source": "https://github.com/someone/steward"}, False),
    (DIGEST, SOURCE, False),
    ("sha256:" + "0" * 12, {WINDOW_LABEL: "1"} | SOURCE, False),
    ("", {WINDOW_LABEL: "1"} | SOURCE, False)])
def test_a_setup_window_has_the_label_a_window_name_and_the_managers_image(image, labels, ours):
    for name in WINDOW_NAMES:
        assert is_window(_c(image, name=name, labels=labels)) is ours
    for name in ("steward-manager-2", "steward", "eager_turing", "", "steward-manager\n"):
        assert is_window(_c(image, name=name, labels=labels)) is False


@pytest.mark.parametrize("value, tag", [("v0.2.0", "v0.2.0"), ("v0.3.0-rc.1", "v0.3.0-rc.1"), ("1", None), ("", None),
                                        ("0.2.0", None), ("v0.2.0\n", None), ("latest", None)])
def test_a_windows_release_is_its_labels_value_when_that_is_a_release_tag(value, tag):
    assert window_release(_c(f"{MANAGER}@{DIGEST}", labels={WINDOW_LABEL: value})) == tag
    assert window_release(_c(f"{MANAGER}@{DIGEST}", labels={})) is None


TOUCHES = re.compile(r"\.rename\(|\.remove_window\(|\bWINDOW_NAMES\b|\bWINDOW_LABEL\b")
IMPORTS = re.compile(r"^from steward_manager\.engine import [^\n]*\bis_window\b", re.MULTILINE)


def _touching() -> dict[str, str]:
    """Every module but engine.py (where the names and the rule are) whose source renames or removes a window, or
    names the window's label or names."""
    return {p.name: p.read_text() for p in sorted(SRC.glob("*.py"))
            if p.name != "engine.py" and TOUCHES.search(p.read_text())}


def test_every_module_that_touches_a_window_uses_the_one_rule():
    touching = _touching()
    assert set(touching) == {"launch.py", "window.py"}      # a new one is added here, with the rule imported
    for name, text in touching.items():
        assert IMPORTS.search(text), f"{name} touches setup windows without engine.is_window"
        assert "is_window(" in text, name


def test_no_module_has_a_rule_of_its_own():
    """The label is read only in engine.py; no window is told by an image pattern or a name anywhere else."""
    for path in sorted(SRC.glob("*.py")):
        text = path.read_text()
        if path.name != "engine.py":
            assert "WINDOW_LABEL" not in text and "app.stewardmoney.window" not in text, path.name
        if path.name in _touching():
            assert "MANAGER_IMAGE_RE" not in text and ".labels" not in text, path.name
            assert not re.search(r"\.name (?:not )?in WINDOW_NAMES", text), path.name
