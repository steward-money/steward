"""Checks run inside a built Steward image, on its own platform: `python - <kind>` from stdin, where kind is
`steward`, `gateway` or `manager`. Standard library plus the image's own packages; the image has no tests/ folder.

EXPECTED_CIPHER_VERSION is what `PRAGMA cipher_version` reports on both builds: the x86_64 image's sqlcipher3-binary
wheel and the arm64 image's sqlcipher3, built from its sdist's bundled SQLCipher. tests/test_cipher.py checks it on
whichever machine runs the tests.

The manager's check uses the runner's network: Steward 0.1.2's published index digest must pass the manager's own
signature check on its tag and be refused on another, which only works when the bundled cosign, the trust root baked in
at build time and verify.py's flags agree.
"""
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

EXPECTED_CIPHER_VERSION = "4.12.0 community"
FIXTURE_DIR = Path("/fixture")                  # tests/fixtures/cipher, mounted read-only by CI
# Repeated from tests/cipher_fixture.py, which the image doesn't have; tests/test_image_check.py asserts they match.
FIXTURE_KEY = bytes(range(32)).hex()
MARKER = "written by the amd64 build"
# A real release, from the 0.1.2 GitHub Release's "Image digests" (the index digest of steward:0.1.2).
KNOWN_IMAGE = "ghcr.io/steward-money/steward"
KNOWN_TAG = "v0.1.2"
KNOWN_DIGEST = "sha256:a63a8ebb86c839fcf29772354980ec3c7c0efc67ffdafe80176cd1ee5e3fac05"
OTHER_TAG = "v0.1.1"
TRUSTED_ROOT_TYPE = "application/vnd.dev.sigstore.trustedroot"


def _pragma(engine, name):
    raw = engine.raw_connection()
    try:
        return raw.driver_connection.execute(f"PRAGMA {name}").fetchone()[0]
    finally:
        raw.close()


def _check_book(tmp: Path) -> None:
    from sqlalchemy import text

    from steward.db.engine import make_engine
    engine = make_engine(tmp / "made" / "book.db", FIXTURE_KEY)
    try:
        with engine.begin() as c:
            c.execute(text("CREATE TABLE t (x INTEGER)"))
        version, cipher, kdf = (_pragma(engine, n) for n in ("cipher_version", "cipher", "kdf_iter"))
    finally:
        engine.dispose()
    assert version == EXPECTED_CIPHER_VERSION, f"cipher_version is {version!r}, want {EXPECTED_CIPHER_VERSION!r}"
    assert cipher == "AES-256-CBC", f"cipher is {cipher!r}"
    assert int(kdf) >= 256000, f"kdf_iter is {kdf}"
    print(f"cipher {version}, {cipher}, kdf_iter {kdf}")


def _check_fixture(tmp: Path) -> None:
    from sqlalchemy import text

    from steward.db.engine import make_engine
    book = tmp / "fixture" / "book-amd64.db"
    book.parent.mkdir()
    shutil.copy(FIXTURE_DIR / "book-amd64.db", book)
    engine = make_engine(book, FIXTURE_KEY)
    try:
        with engine.connect() as c:
            got = c.execute(text("SELECT body FROM note")).scalar()
    finally:
        engine.dispose()
    assert got == MARKER, f"the amd64 book read {got!r}"
    print("the amd64 book opens")


def _check_gateway() -> None:
    import torch
    assert torch.version.cuda is None, f"torch is a CUDA build ({torch.version.cuda})"
    print("torch is the CPU build")
    import gliner  # noqa: F401
    import presidio_analyzer  # noqa: F401
    print("gliner and presidio import")


def _check_pdf() -> None:
    """On a machine the sandbox runs on (confine.SUPPORTED), the PDF reader confines itself in this image, under
    Docker's default seccomp profile; on any other machine the image refuses PDFs and says why."""
    from steward_pdf import confine, sandbox
    report = sandbox.confinement()
    can = sandbox.can_wall(report)
    machine = confine._machine()
    if confine.machine_supported():
        assert can, f"the PDF reader can't confine itself on {machine}: {report!r}"
        print("the PDF reader confines itself here")
    else:
        assert not can, f"the PDF reader confines itself on {machine}, where the sandbox is off: {report!r}"
        assert machine in confine.machine_line(), confine.machine_line()
        print(f"the PDF reader waits on {machine}")


def _check_signature() -> None:
    from steward_manager import verify
    verify.verify(KNOWN_IMAGE, KNOWN_DIGEST, KNOWN_TAG)
    print(f"{KNOWN_IMAGE}@{KNOWN_DIGEST} is signed on {KNOWN_TAG}")
    try:
        verify.verify(KNOWN_IMAGE, KNOWN_DIGEST, OTHER_TAG)
    except verify.NotSigned:
        print(f"and refused on {OTHER_TAG}")
    else:
        raise AssertionError(f"the signature passed on {OTHER_TAG}, so the identity isn't being checked")


def _check_manager() -> None:
    for argv in (["cosign", "version"], ["docker-compose", "version"]):
        run = subprocess.run(argv, capture_output=True, text=True)
        assert run.returncode == 0, f"{argv[0]} version exited {run.returncode}: {run.stderr[-300:]!r}"
        print(f"{argv[0]} runs")
    import steward_manager.server  # noqa: F401
    try:
        import steward  # noqa: F401
    except ModuleNotFoundError:
        print("steward_manager imports, and Steward isn't in the image")
    else:
        raise AssertionError("Steward's package is in the manager's image")
    from steward_manager import server, verify
    media = json.loads(verify.TRUSTED_ROOT.read_text()).get("mediaType", "")
    assert media.startswith(TRUSTED_ROOT_TYPE), f"the trust root's mediaType is {media!r}"
    print(f"trust root {media}")
    assert (server.DIST / "manager.html").is_file(), f"{server.DIST}/manager.html is missing"
    _check_signature()


def main(argv: list[str]) -> int:
    if len(argv) != 1 or argv[0] not in ("steward", "gateway", "manager"):
        print("usage: python - steward|gateway|manager", file=sys.stderr)
        return 1
    try:
        if argv[0] == "manager":
            _check_manager()
        else:
            with tempfile.TemporaryDirectory() as d:
                for step in (_check_book, _check_fixture):
                    step(Path(d))
            _check_pdf()
            if argv[0] == "gateway":
                _check_gateway()
    except Exception as e:                      # any failure, an import error included, fails the image
        print(f"FAILED: {type(e).__name__}: {e}")
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
