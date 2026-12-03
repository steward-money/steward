"""The signature check: cosign, bundled in the manager's image, verifies that one exact digest was signed by Steward's
release workflow on this manager's own release tag.

cosign checks the signature's certificate against Sigstore's public-good trust root, baked into the image at build time,
and the transparency-log proof carried in the signature itself, so `--offline=true` makes no call to Rekor or to
Sigstore's TUF server. The only network it uses is the registry, to fetch the signature: ghcr.io, and the GitHub host
ghcr.io answers a download with a redirect to (pkg-containers.githubusercontent.com). cosign gets no registry
credentials and no GITHUB_TOKEN: its environment is PATH and HOME only.

cosign's exit code alone isn't trusted. Its output must be a non-empty JSON array in which every item names this digest
and this repository, the same check docs/guides/upgrade.md teaches. What an item must be is in `_names`."""
import json
import subprocess
from pathlib import Path

from steward_manager.compose import PATH
from steward_manager.engine import DIGEST_RE, REPO_RE
from steward_manager.release import IDENTITY_PREFIX, ISSUER, TAG_RE

COSIGN = "/usr/local/bin/cosign"
TRUSTED_ROOT = Path("/app/sigstore/trusted_root.json")
TIMEOUT_S = 90


class NotSigned(Exception):
    """The image isn't signed by this release, or its signature couldn't be checked. Nothing from it may run."""


class TimedOut(NotSigned):
    """cosign didn't finish in TIMEOUT_S. Nothing from the image may run, as for any NotSigned; it says the check
    wasn't made, not that the signature is wrong (signed.check reads it as CouldNotCheck)."""


SIGNATURE_TYPE = "https://sigstore.dev/cosign/sign/v1"      # what cosign 3 calls a signature of a container image


class _Twice(ValueError):
    """A JSON object gave one key twice."""


def _no_key_twice(pairs: list) -> dict:
    """json's object_pairs_hook: readers disagree on which of two same keys counts, so neither is taken."""
    made = dict(pairs)
    if len(made) != len(pairs):
        raise _Twice
    return made


def _names(item: object, digest: str, image: str) -> bool:
    """Whether one item of cosign's answer is a signature of `image` at `digest` and of nothing else.

    `critical` is the part a signature's reader must understand whole, so it must be exactly these three things, each
    with exactly one field, and a field more anywhere in it is a refusal:
      image.docker-manifest-digest      `digest`, exactly;
      identity.docker-reference         `image`, exactly, or `image@digest`, exactly. cosign 3 writes the second when
                                        it signs `image@digest`, which is how release.yml signs. No tag, no other
                                        digest, nothing before or after: the two are compared as whole strings;
      type                              SIGNATURE_TYPE.
    `optional`, beside it, holds a signature's annotations and is not read."""
    if not isinstance(item, dict) or set(item) - {"critical", "optional"}:
        return False
    critical = item.get("critical")
    if not isinstance(critical, dict) or set(critical) != {"identity", "image", "type"}:
        return False
    identity, about = critical["identity"], critical["image"]
    if not (isinstance(identity, dict) and set(identity) == {"docker-reference"}
            and isinstance(about, dict) and set(about) == {"docker-manifest-digest"}):
        return False
    reference, signed = identity["docker-reference"], about["docker-manifest-digest"]
    return (isinstance(signed, str) and signed == digest
            and isinstance(reference, str) and reference in (image, f"{image}@{digest}")
            and isinstance(critical["type"], str) and critical["type"] == SIGNATURE_TYPE)


def verify(image: str, digest: str, tag: str, *, run=subprocess.run, timeout_s: float = TIMEOUT_S) -> None:
    """Pass only when cosign finds `image@digest` signed by release.yml on refs/tags/<tag>; else raise NotSigned
    (TimedOut, which is one, when cosign didn't finish in `timeout_s`).
    Arguments that aren't a repository, a digest and a release tag are a ValueError, before cosign runs."""
    if not (REPO_RE.fullmatch(image) and DIGEST_RE.fullmatch(digest) and TAG_RE.fullmatch(tag)):
        raise ValueError("verify takes a repository, a sha256 digest and a release tag")
    argv = [COSIGN, "verify", "--offline=true", "--trusted-root", str(TRUSTED_ROOT),
            "--certificate-identity", IDENTITY_PREFIX + tag, "--certificate-oidc-issuer", ISSUER,
            f"{image}@{digest}"]
    try:
        done = run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout_s,
                   env={"PATH": PATH, "HOME": "/tmp"})
    except subprocess.TimeoutExpired:
        raise TimedOut("cosign didn't finish checking the signature") from None
    except OSError:
        raise NotSigned("cosign couldn't run") from None
    if done.returncode != 0:
        raise NotSigned("cosign refused the signature")
    try:
        items = json.loads(done.stdout or "", object_pairs_hook=_no_key_twice)
    except (ValueError, RecursionError):
        raise NotSigned("cosign's answer couldn't be read") from None
    if not (isinstance(items, list) and items and all(_names(item, digest, image) for item in items)):
        raise NotSigned("the signature is for another image")
