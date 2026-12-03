"""The signature check as the runs use it (simple install 8): a check that fails while ghcr.io answers is an image that
isn't Steward's, and one that fails while ghcr.io is away is a check that couldn't be made. Which it is comes from one
more question to ghcr.io, never from anything cosign printed. ghcr.io and cosign are the fakes in
tests/manager_fakes.py."""
import httpx2
import pytest

from steward_manager import signed
from steward_manager.release import STEWARD_IMAGE
from steward_manager.signed import CouldNotCheck
from steward_manager.verify import NotSigned
from tests.manager_fakes import TIMED_OUT, fake_verify

DIGEST = "sha256:" + "a" * 64
TAG = "v0.2.0"


def _tag_lists(world) -> list[httpx2.URL]:
    return [u for u in world.registry.urls if u.path.endswith("/tags/list")]


def test_a_signature_that_fails_while_ghcr_answers_is_not_signed(world):
    world.verify_ok = False
    with pytest.raises(NotSigned):
        signed.check(world.deps, STEWARD_IMAGE, DIGEST, TAG)
    (asked,) = _tag_lists(world)
    assert (asked.host, asked.path) == ("ghcr.io", "/v2/steward-money/steward/tags/list")
    assert world.verified == [(STEWARD_IMAGE, DIGEST, TAG)]


@pytest.mark.parametrize("away", ["offline", "503", "no_token", "unreadable"])
def test_a_signature_that_fails_while_ghcr_is_away_could_not_be_checked(world, away):
    world.verify_ok = False
    if away == "offline":
        world.offline = True
    elif away == "503":
        world.registry.answer_with(httpx2.Response(503))
    elif away == "no_token":
        world.registry.answer_with(httpx2.Response(200, json={}), on="/token")
    else:
        world.registry.answer_with(httpx2.Response(200, content=b"<html>sign in to the network</html>"),
                                   on="/tags/list")
    with pytest.raises(CouldNotCheck):
        signed.check(world.deps, STEWARD_IMAGE, DIGEST, TAG)


def test_a_good_signature_asks_ghcr_nothing_more(world):
    world.offline = True                      # even with ghcr.io away: a check that passed is a check that was made
    signed.check(world.deps, STEWARD_IMAGE, DIGEST, TAG)
    assert world.registry.requests == [] and world.calls == ["verify"]


@pytest.mark.parametrize("said", ["the signature didn't check out", TIMED_OUT, "cosign couldn't run",
                                  "ghcr.io couldn't be reached", "no space left on device", ""])
def test_nothing_cosign_printed_decides_which_it_is(world, said):
    def verify(image: str, digest: str, tag: str) -> None:
        raise NotSigned(said)
    world.deps.verify = verify
    with pytest.raises(NotSigned):
        signed.check(world.deps, STEWARD_IMAGE, DIGEST, TAG)
    world.offline = True
    with pytest.raises(CouldNotCheck):
        signed.check(world.deps, STEWARD_IMAGE, DIGEST, TAG)


@pytest.mark.parametrize("ghcr", ["answers", "away"])
def test_a_check_that_ran_out_of_time_could_not_be_checked_whatever_ghcr_answers(world, ghcr):
    """cosign didn't finish: no check was made, so it is never said that the image isn't Steward's. It has its own
    words, and ghcr.io isn't asked what it wouldn't change."""
    world.deps.verify = fake_verify(False, timed_out=True)
    world.offline = ghcr == "away"
    with pytest.raises(CouldNotCheck) as e:
        signed.check(world.deps, STEWARD_IMAGE, DIGEST, TAG)
    assert str(e.value) == "the signature check didn't finish in time" and not isinstance(e.value, NotSigned)
    assert world.registry.requests == [] and _tag_lists(world) == []


def test_the_real_checks_timeout_is_the_one_that_is_read(world):
    """verify.verify itself, with a cosign that hangs: what it raises is what signed.check reads as unchecked."""
    import subprocess

    from steward_manager import verify as verify_module

    def hangs(argv, **kw):
        raise subprocess.TimeoutExpired(argv, kw["timeout"])
    world.deps.verify = lambda image, digest, tag: verify_module.verify(image, digest, tag, run=hangs, timeout_s=1)
    with pytest.raises(CouldNotCheck):
        signed.check(world.deps, STEWARD_IMAGE, DIGEST, TAG)


def test_a_check_that_couldnt_run_for_another_reason_is_raised_as_it_is(world):
    def verify(image: str, digest: str, tag: str) -> None:
        raise OSError("no cosign")
    world.deps.verify = verify
    with pytest.raises(OSError):
        signed.check(world.deps, STEWARD_IMAGE, DIGEST, TAG)


def test_could_not_check_says_nothing_of_the_image_or_the_network(world):
    world.verify_ok = False
    world.offline = True
    with pytest.raises(CouldNotCheck) as e:
        signed.check(world.deps, STEWARD_IMAGE, DIGEST, TAG)
    assert DIGEST not in str(e.value) and e.value.__cause__ is None and e.value.__suppress_context__
