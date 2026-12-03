"""The release this manager starts. Its image bakes in STEWARD_RELEASE_TAG; the Steward image it pulls must be signed by
the release workflow on that same tag."""
import os
import re
from collections.abc import Mapping

STEWARD_IMAGE = "ghcr.io/steward-money/steward"
MANAGER_IMAGE = "ghcr.io/steward-money/steward-manager"     # the setup window's own image
IDENTITY_PREFIX = "https://github.com/steward-money/steward/.github/workflows/release.yml@refs/tags/"
ISSUER = "https://token.actions.githubusercontent.com"
SOURCE_LABEL = "org.opencontainers.image.source"
# What the release workflow puts in SOURCE_LABEL on every image it publishes, the manager's, proxy's and gateway's too.
SOURCE_RE = re.compile(r"(?:https?://)?github\.com/steward-money/steward(?:\.git)?/?", re.IGNORECASE)
# ASCII only: \d would also take digits from other scripts, which no tag has.
TAG_RE = re.compile(r"v\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)?", re.ASCII)


def release_tag(env: Mapping[str, str] = os.environ) -> str | None:
    """STEWARD_RELEASE_TAG when it is a release tag, else None (a build with no tag starts nothing)."""
    tag = env.get("STEWARD_RELEASE_TAG", "")
    return tag if TAG_RE.fullmatch(tag) else None


def version(tag: str) -> str:
    """The image tag for a release tag: "v0.2.0" -> "0.2.0"."""
    if not TAG_RE.fullmatch(tag):
        raise ValueError("not a release tag")
    return tag[1:]
