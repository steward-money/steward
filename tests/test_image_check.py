"""scripts/image_check.py runs inside a built image, where there is no tests/ folder: it repeats the fixture's key and
marker, and these tests keep the copy honest."""
import ast
import importlib.util
import sys
from pathlib import Path

import pytest

from tests import cipher_fixture

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("image_check", ROOT / "scripts" / "image_check.py")
ic = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ic)


def test_the_image_check_repeats_the_fixture_key_and_marker_exactly():
    assert (ic.FIXTURE_KEY, ic.MARKER) == (cipher_fixture.FIXTURE_KEY, cipher_fixture.MARKER)


def test_the_image_check_passes_here_and_fails_on_another_sqlcipher(tmp_path, monkeypatch):
    monkeypatch.setattr(ic, "FIXTURE_DIR", ROOT / "tests" / "fixtures" / "cipher")
    monkeypatch.setattr(ic, "_check_pdf", lambda: None)             # its own test below; a real child is not for here
    assert ic.main(["steward"]) == 0
    monkeypatch.setattr(ic, "EXPECTED_CIPHER_VERSION", "3.4.1")
    assert ic.main(["steward"]) == 1


def test_the_image_check_uses_only_what_the_image_has():
    tree = ast.parse((ROOT / "scripts/image_check.py").read_text())
    tops = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names} | {
        n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
    assert tops <= set(sys.stdlib_module_names) | {"steward", "steward_pdf", "steward_manager", "sqlalchemy", "torch",
                                                   "gliner", "presidio_analyzer"}


def test_the_manager_check_knows_a_real_release():
    """CI checks the built manager against Steward 0.1.2's published index digest: its signature passes on its own tag
    and is refused on another, so the bundled cosign, the baked-in trust root and verify.py's flags agree."""
    from steward_manager.engine import DIGEST_RE
    from steward_manager.release import STEWARD_IMAGE, TAG_RE
    assert ic.KNOWN_IMAGE == STEWARD_IMAGE == "ghcr.io/steward-money/steward"
    assert ic.KNOWN_TAG == "v0.1.2" and ic.OTHER_TAG == "v0.1.1"
    assert TAG_RE.fullmatch(ic.KNOWN_TAG) and TAG_RE.fullmatch(ic.OTHER_TAG)
    assert DIGEST_RE.fullmatch(ic.KNOWN_DIGEST)


def test_manager_is_a_kind_the_check_runs_without_steward(monkeypatch):
    ran = []
    monkeypatch.setattr(ic, "_check_manager", lambda: ran.append("manager"))
    monkeypatch.setattr(ic, "_check_book", lambda tmp: ran.append("book"))
    monkeypatch.setattr(ic, "_check_fixture", lambda tmp: ran.append("fixture"))
    assert ic.main(["manager"]) == 0 and ran == ["manager"]
    assert ic.main(["proxy"]) == 1


def test_the_signature_check_fails_unless_only_the_releases_own_tag_passes(monkeypatch):
    from steward_manager import verify
    seen = []
    monkeypatch.setattr(verify, "verify", lambda image, digest, tag: seen.append((image, digest, tag)))
    with pytest.raises(AssertionError):
        ic._check_signature()                   # a cosign that passes any tag isn't checking the identity
    assert seen == [(ic.KNOWN_IMAGE, ic.KNOWN_DIGEST, "v0.1.2"), (ic.KNOWN_IMAGE, ic.KNOWN_DIGEST, "v0.1.1")]

    def only_its_own_tag(image, digest, tag):
        if tag != ic.KNOWN_TAG:
            raise verify.NotSigned("cosign refused the signature")
    monkeypatch.setattr(verify, "verify", only_its_own_tag)
    ic._check_signature()

    def refuses_all(image, digest, tag):
        raise verify.NotSigned("cosign refused the signature")
    monkeypatch.setattr(verify, "verify", refuses_all)
    with pytest.raises(verify.NotSigned):
        ic._check_signature()


def test_the_pdf_check_wants_confinement_where_the_sandbox_runs_and_a_refusal_elsewhere(monkeypatch):
    from steward_pdf import confine, sandbox
    good = {"confined": True, "seccomp": 2, "walled": True, "probe": "refused", "canary": "ok"}
    machine = {"name": "x86_64"}
    monkeypatch.setattr(confine, "_machine", lambda: machine["name"])
    monkeypatch.setattr(sandbox, "confinement", lambda: good)
    ic._check_pdf()
    monkeypatch.setattr(sandbox, "confinement", lambda: {})
    with pytest.raises(AssertionError):
        ic._check_pdf()
    # arm64 is held to the same: the arm64 images must confine under Docker's default profile on the arm64 runner
    machine["name"] = "aarch64"
    with pytest.raises(AssertionError, match="can't confine itself on aarch64"):
        ic._check_pdf()
    monkeypatch.setattr(sandbox, "confinement", lambda: good)
    ic._check_pdf()
    # a machine with no table must refuse, and a good report there fails the check
    for name in ("riscv64", "armv8l"):
        machine["name"] = name
        with pytest.raises(AssertionError, match="where the sandbox is off"):
            ic._check_pdf()
        monkeypatch.setattr(sandbox, "confinement", lambda: {})
        ic._check_pdf()
        monkeypatch.setattr(sandbox, "confinement", lambda: good)
