"""The manager's release tag (simple install 3a): baked into its image, it names the one Steward release the manager
starts and the signing identity that release must carry."""
import pytest

from steward_manager.release import IDENTITY_PREFIX, ISSUER, STEWARD_IMAGE, release_tag, version


@pytest.mark.parametrize("tag", ["v0.2.0", "v0.2.0-rc.1", "v10.20.300"])
def test_the_release_tag_comes_from_the_environment_and_must_look_like_one(tag):
    assert release_tag({"STEWARD_RELEASE_TAG": tag}) == tag


@pytest.mark.parametrize("tag", ["", "0.2.0", "v0.2", "v0.2.0;rm", "v0.2.0\n", " v0.2.0", "v0.2.0-", "v0.2.0-rc/1",
                                 "v٠.2.0", "V0.2.0"])
def test_anything_else_is_no_release_tag(tag):
    assert release_tag({"STEWARD_RELEASE_TAG": tag}) is None


def test_no_variable_is_no_release_tag():
    assert release_tag({}) is None


def test_the_version_drops_the_v_and_refuses_what_is_not_a_tag():
    assert version("v0.2.0") == "0.2.0" and version("v0.2.0-rc.1") == "0.2.0-rc.1"
    with pytest.raises(ValueError):
        version("0.2.0")


def test_the_signing_identity_is_the_release_workflow_on_a_tag():
    assert STEWARD_IMAGE == "ghcr.io/steward-money/steward"
    assert IDENTITY_PREFIX == "https://github.com/steward-money/steward/.github/workflows/release.yml@refs/tags/"
    assert ISSUER == "https://token.actions.githubusercontent.com"
