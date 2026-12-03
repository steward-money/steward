"""Release notes for a version tag, used by .github/workflows/release.yml. Standard library only, so the workflow runs
it with the runner's own python3.

  python3 scripts/release_notes.py check v0.1.2
      Prints docs/releases/0.1.2.md, or exits 1 and says why: the tag isn't vX.Y.Z (with an optional -suffix), the file
      is missing, or its ## headings aren't exactly HEADINGS, in order.

  python3 scripts/release_notes.py body v0.1.2 < digests
      Prints the notes file with an "## Image digests" section after it. stdin is the list the manifest job signed,
      scripts/image_digests.sh verify's output for each image: an index line "<image>:<version> <sha256 digest>", such as
      "ghcr.io/steward-money/steward:0.1.2 sha256:...", then "<image>:<version> <sha256 digest> <platform>" for each
      of PLATFORMS, in that order. Every image must carry the tag's version, and the list must hold the manager: the
      notes end with "## Start Steward's setup", the two lines src/steward_manager/pasted.py gives, each pinned to the
      manager's signed index digest.
"""
import importlib.util
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Loaded by path, not imported: release.yml and the tests run this script with -I and without the package installed.
_spec = importlib.util.spec_from_file_location("steward_manager_pasted", ROOT / "src" / "steward_manager" / "pasted.py")
pasted = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pasted)
NOTES = "docs/releases"
HEADINGS = ("## What's new", "## Before you upgrade", "## Verify the images", "## Issues fixed")
TAG = re.compile(r"v(\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)?)")
IMAGE = re.compile(r"ghcr\.io/[a-z0-9-]+/[a-z0-9-]+")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
FENCE = re.compile(r"^ *```")
PLATFORMS = ("linux/amd64", "linux/arm64")
SETUP_LEAD = "With Docker running, paste the line for your computer into a terminal and open the address it prints."
SETUP_LINES = (("Windows (PowerShell)", "powershell"), ("Mac and Linux", "bash"))
DIGESTS_LEAD = ("Each image's first digest covers both platforms, and Docker pulls the one for your computer. The platform "
                "digests are for checking one platform on its own.")


class NotesError(Exception):
    pass


def version_of(tag: str) -> str:
    m = TAG.fullmatch(tag)
    if not m:
        raise NotesError(f"{tag!r} isn't a version tag like v0.1.2")
    return m[1]


def headings(text: str) -> list[str]:
    """The ## lines outside ``` blocks."""
    found, inside = [], False
    for line in text.splitlines():
        if FENCE.match(line):
            inside = not inside
        elif not inside and line.startswith("## "):
            found.append(line.rstrip())
    return found


def check(tag: str, root: Path = ROOT) -> Path:
    """The notes file for the tag, after checking it exists and has exactly HEADINGS, in order."""
    rel = f"{NOTES}/{version_of(tag)}.md"
    path = root / rel
    if not path.is_file():
        raise NotesError(f"{rel} is missing: write the release notes before tagging")
    found = headings(path.read_text(encoding="utf-8"))
    if tuple(found) != HEADINGS:
        raise NotesError(f"{rel} has the sections {found}, not {list(HEADINGS)}")
    return path


def digest_lines(version: str, digests: str) -> list[tuple[str, str, str | None]]:
    """Each non-blank line as (ref, digest, platform), platform None on an index line."""
    found = []
    for line in digests.splitlines():
        if not line.strip():
            continue
        parts = line.split()
        if len(parts) not in (2, 3):
            raise NotesError(f"{line!r} isn't '<image>:<version> <digest>' or '<image>:<version> <digest> <platform>'")
        ref, digest, platform = parts[0], parts[1], parts[2] if len(parts) == 3 else None
        image, _, ref_version = ref.rpartition(":")
        if not IMAGE.fullmatch(image) or ref_version != version:
            raise NotesError(f"{ref!r} isn't a ghcr.io image tagged {version}")
        if not DIGEST.fullmatch(digest):
            raise NotesError(f"{digest!r} isn't a sha256 digest")
        if platform is not None and platform not in PLATFORMS:
            raise NotesError(f"{platform!r} isn't one of {', '.join(PLATFORMS)}")
        found.append((ref, digest, platform))
    return found


def body(tag: str, digests: str, root: Path = ROOT) -> str:
    """The notes file, an "## Image digests" section listing each image, its tag, its index digest and the digest of
    each platform in PLATFORMS, then "## Start Steward's setup" with the manager's pasted lines, pinned to its index."""
    version, notes = version_of(tag), check(tag, root).read_text(encoding="utf-8")
    lines, rows, i = digest_lines(version, digests), [], 0
    while i < len(lines):
        ref, digest, platform = lines[i]
        if platform is not None:
            raise NotesError(f"{ref} {platform} comes before its index line")
        group = lines[i + 1:i + 1 + len(PLATFORMS)]
        if [(r, p) for r, _d, p in group] != [(ref, p) for p in PLATFORMS]:
            raise NotesError(f"{ref} needs its index line followed by one line for each of {', '.join(PLATFORMS)}, "
                             "in that order")
        rows.append(f"- `{ref}` `{digest}`")
        rows += [f"  - {p} `{d}`" for _r, d, p in group]
        i += 1 + len(PLATFORMS)
    if not rows:
        raise NotesError("no image digests")
    manager = f"{pasted.IMAGE}:{version}"
    index = next((d for r, d, p in lines if r == manager and p is None), None)
    if index is None:
        raise NotesError(f"no digests for {manager}: the notes can't give the setup lines without it")
    setup = "\n\n".join(f"{label}\n\n```\n{pasted.line(shell, version, index)}\n```"
                        for label, shell in SETUP_LINES)
    return (notes.rstrip("\n") + "\n\n## Image digests\n\n" + DIGESTS_LEAD + "\n\n" + "\n".join(rows) + "\n"
            + "\n## Start Steward's setup\n\n" + SETUP_LEAD + "\n\n" + setup + "\n")


def main(argv: list[str]) -> int:
    try:
        if len(argv) == 2 and argv[0] == "check":
            print(check(argv[1]).relative_to(ROOT).as_posix())
        elif len(argv) == 2 and argv[0] == "body":
            sys.stdout.write(body(argv[1], sys.stdin.read()))
        else:
            print("usage: release_notes.py check <tag> | body <tag> < digests", file=sys.stderr)
            return 2
    except NotesError as e:
        print(f"release notes: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
