"""The signature check as the runs use it, telling an image that isn't Steward's from a check that couldn't be made.

cosign fetches the signature from ghcr.io, so with ghcr.io away it fails the same way a wrong signature does. When the
check fails, ghcr.io is asked one more thing (the image's tag list): no answer means the check couldn't be made, and
an answer means the signature was there to fetch and didn't match. A cosign that ran out of time (verify.TimedOut)
made no check at all, whatever ghcr.io answers now: a slow fetch isn't a wrong signature, and it is never said to be
one. Nothing cosign printed is read. Either way nothing from the image may run, and the caller removes it."""
from typing import TYPE_CHECKING

from steward_manager.registry import RegistryError
from steward_manager.verify import TimedOut

if TYPE_CHECKING:
    from steward_manager.server import Deps


class CouldNotCheck(Exception):
    """The signature couldn't be fetched or checked. It says nothing about the image, which still may not run."""


def check(deps: "Deps", image: str, digest: str, tag: str) -> None:
    """Pass only when `deps.verify` does. When it raises: CouldNotCheck if the check ran out of time or ghcr.io can't
    be reached now, else its own error again (verify.NotSigned)."""
    try:
        deps.verify(image, digest, tag)
    except TimedOut:
        raise CouldNotCheck("the signature check didn't finish in time") from None
    except Exception:
        try:
            deps.registry.tags(image)
        except RegistryError:
            raise CouldNotCheck("ghcr.io couldn't be reached to check the signature") from None
        raise
