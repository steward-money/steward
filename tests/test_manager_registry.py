"""The manager's registry client (simple install 3a): it resolves Steward's release tag on ghcr.io to the index digest
the signature covers and this machine's platform manifest, checking every byte against its digest. ghcr.io is always
the fake in tests/manager_fakes.py."""
import json

import httpx2
import pytest

from steward_manager.registry import (ARCH, HOST, MAX_PAGES, USER_AGENT, Offline, Registry, RegistryError,
                                      Resolved)
from tests.manager_fakes import FakeRegistry

IMAGE = "ghcr.io/steward-money/steward"
MANAGER = "ghcr.io/steward-money/steward-manager"
TAGS_PATH = "/v2/steward-money/steward-manager/tags/list"


def test_the_manager_talks_only_to_ghcr_io(fake_registry):
    Registry(fake_registry.transport).resolve(IMAGE, "0.2.0", "x86_64")
    assert HOST == "ghcr.io"
    assert {u.host for u in fake_registry.urls} == {"ghcr.io"}
    assert {u.scheme for u in fake_registry.urls} == {"https"}
    with pytest.raises(ValueError):
        Registry(fake_registry.transport).resolve("docker.io/library/steward", "0.2.0", "x86_64")


@pytest.mark.parametrize("image, tag", [
    ("ghcr.io/someone/steward", "0.2.0"),
    ("ghcr.io/steward-money", "0.2.0"),
    ("ghcr.io/steward-money/", "0.2.0"),
    ("ghcr.io/steward-money/../someone/steward", "0.2.0"),
    ("ghcr.io/steward-money/steward?x=1", "0.2.0"),
    ("ghcr.io.evil.example/steward-money/steward", "0.2.0"),
    ("ghcr.io/steward-money/Steward", "0.2.0"),
    (IMAGE, ""),
    (IMAGE, "../0.2.0"),
    (IMAGE, "0.2.0/x"),
    (IMAGE, "sha256:" + "a" * 64),
    (IMAGE, "-0.2.0"),
])
def test_anything_but_a_steward_money_repository_and_a_tag_is_refused_before_any_request(fake_registry, image, tag):
    with pytest.raises(ValueError):
        Registry(fake_registry.transport).resolve(image, tag, "x86_64")
    assert fake_registry.requests == []


def test_the_pull_token_is_anonymous_and_scoped_to_this_repository(fake_registry):
    Registry(fake_registry.transport).resolve(IMAGE, "0.2.0", "x86_64")
    token, *manifests = fake_registry.requests
    assert token.url.path == "/token"
    assert dict(token.url.params) == {"scope": "repository:steward-money/steward:pull", "service": "ghcr.io"}
    assert "authorization" not in token.headers
    assert [r.url.path for r in manifests] == ["/v2/steward-money/steward/manifests/0.2.0",
                                               f"/v2/steward-money/steward/manifests/{fake_registry.platform_digest['amd64']}"]
    assert all(r.headers["authorization"] == f"Bearer {FakeRegistry.TOKEN}" for r in manifests)
    assert "application/vnd.oci.image.index.v1+json" in manifests[0].headers["accept"]
    assert "application/vnd.docker.distribution.manifest.list.v2+json" in manifests[0].headers["accept"]


def test_resolve_picks_this_engines_platform_and_sums_its_layers(fake_registry):
    registry = Registry(fake_registry.transport)
    arm = registry.resolve(IMAGE, "0.2.0", "aarch64")
    assert arm == Resolved(digest=fake_registry.digest, platform_digest=fake_registry.platform_digest["arm64"],
                           size_bytes=fake_registry.size_bytes["arm64"])
    intel = registry.resolve(IMAGE, "0.2.0", "x86_64")
    assert intel.platform_digest == fake_registry.platform_digest["amd64"]
    assert intel.size_bytes == fake_registry.size_bytes["amd64"] != arm.size_bytes
    assert intel.digest == arm.digest
    assert ARCH == {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}


def test_resolve_takes_the_digest_from_the_bytes_and_reads_a_docker_list_too(fake_registry):
    index = json.loads(fake_registry.served["0.2.0"][0])
    index["mediaType"] = FakeRegistry.LIST_TYPE
    body = json.dumps(index).encode()
    fake_registry.served["0.2.0"] = (body, FakeRegistry.LIST_TYPE)
    fake_registry.digest_headers["0.2.0"] = None      # no Docker-Content-Digest: the bytes alone decide
    resolved = Registry(fake_registry.transport).resolve(IMAGE, "0.2.0", "x86_64")
    assert resolved.digest == FakeRegistry.sha(body)


def test_resolve_checks_the_bytes_against_their_digest(fake_registry):
    digest = fake_registry.platform_digest["amd64"]
    body, media_type = fake_registry.served[digest]
    fake_registry.served[digest] = (body.replace(b'"size": 1000', b'"size": 1'), media_type)
    with pytest.raises(RegistryError):
        Registry(fake_registry.transport).resolve(IMAGE, "0.2.0", "x86_64")


def test_a_docker_content_digest_that_disagrees_with_the_bytes_is_refused(fake_registry):
    fake_registry.digest_headers["0.2.0"] = "sha256:" + "c" * 64
    with pytest.raises(RegistryError):
        Registry(fake_registry.transport).resolve(IMAGE, "0.2.0", "x86_64")


@pytest.mark.parametrize("change", [
    lambda index: index.update(mediaType="application/vnd.oci.image.manifest.v1+json"),
    lambda index: index.update(manifests=[]),
    lambda index: index.update(manifests="nope"),
    lambda index: index["manifests"][0].update(digest="sha256:../../../token"),
    lambda index: index["manifests"][0].update(digest="sha256:" + "A" * 64),
    lambda index: index["manifests"].append(dict(index["manifests"][0])),
])
def test_an_index_that_is_not_one_clear_platform_entry_is_refused(fake_registry, change):
    index = json.loads(fake_registry.served["0.2.0"][0])
    change(index)
    body = json.dumps(index).encode()
    fake_registry.served["0.2.0"] = (body, FakeRegistry.INDEX_TYPE)
    fake_registry.digest_headers["0.2.0"] = FakeRegistry.sha(body)
    with pytest.raises(RegistryError):
        Registry(fake_registry.transport).resolve(IMAGE, "0.2.0", "x86_64")
    assert len(fake_registry.requests) == 2            # the token and the index; nothing fetched by a bad digest


@pytest.mark.parametrize("layers", [[{"size": -1}], [{"size": True}], [{"size": "5"}], [{}], "nope"])
def test_a_platform_manifest_with_sizes_that_are_not_counts_is_refused(fake_registry, layers):
    digest = fake_registry.platform_digest["amd64"]
    manifest = json.loads(fake_registry.served[digest][0])
    manifest["layers"] = layers
    fake_registry.replace_platform("amd64", json.dumps(manifest).encode())
    with pytest.raises(RegistryError):
        Registry(fake_registry.transport).resolve(IMAGE, "0.2.0", "x86_64")


def test_an_engine_on_another_architecture_has_no_image(fake_registry):
    with pytest.raises(RegistryError):
        Registry(fake_registry.transport).resolve(IMAGE, "0.2.0", "s390x")


@pytest.mark.parametrize("on", ["/token", "/manifests/0.2.0", "/manifests/sha256:"])
@pytest.mark.parametrize("status", [301, 302, 307, 308])
def test_redirects_are_not_followed(fake_registry, status, on):
    fake_registry.answer_with(httpx2.Response(status, headers={"Location": "https://evil.example/v2/x"}), on=on)
    with pytest.raises(RegistryError):
        Registry(fake_registry.transport).resolve(IMAGE, "0.2.0", "x86_64")
    assert {u.host for u in fake_registry.urls} == {"ghcr.io"}


@pytest.mark.parametrize("on, response", [
    ("/token", httpx2.Response(401, json={"errors": [{"code": "UNAUTHORIZED"}]})),
    ("/token", httpx2.Response(200, json={"no": "token"})),
    ("/token", httpx2.Response(200, json={"token": ["not", "text"]})),
    ("/token", httpx2.Response(200, content=b"not json")),
    ("/manifests/0.2.0", httpx2.Response(404, json={"errors": [{"code": "MANIFEST_UNKNOWN"}]})),
    ("/manifests/0.2.0", httpx2.Response(500)),
    ("/manifests/0.2.0", httpx2.Response(200, content=b"not json")),
    ("/manifests/0.2.0", httpx2.Response(200, json=["not", "an", "index"])),
    ("/manifests/sha256:", httpx2.Response(200, content=b"not json")),
])
def test_a_registry_error_or_an_unreadable_answer_is_a_registry_error(fake_registry, on, response):
    fake_registry.answer_with(response, on=on)
    with pytest.raises(RegistryError) as raised:
        Registry(fake_registry.transport).resolve(IMAGE, "0.2.0", "x86_64")
    assert not isinstance(raised.value, Offline)


def test_an_oversized_manifest_is_refused(fake_registry):
    fake_registry.answer_with(httpx2.Response(200, content=b"[" + b" " * (5 * 2**20) + b"]"))
    with pytest.raises(RegistryError):
        Registry(fake_registry.transport).resolve(IMAGE, "0.2.0", "x86_64")


@pytest.mark.parametrize("error", [httpx2.ConnectError("no route to host"), httpx2.ConnectTimeout("timed out"),
                                   httpx2.ReadTimeout("timed out")])
def test_no_network_is_offline(error):
    def unreachable(request: httpx2.Request) -> httpx2.Response:
        raise error

    with pytest.raises(Offline):
        Registry(httpx2.MockTransport(unreachable)).resolve(IMAGE, "0.2.0", "x86_64")
    assert issubclass(Offline, RegistryError)


# The tag list (3b's update check)

def tag_page(fake_registry: FakeRegistry, response: httpx2.Response) -> None:
    """steward-manager's tag list answers every page with `response`."""
    fake_registry.tags["steward-manager"] = []
    fake_registry.answer_with(response, on="/tags/list")


def test_every_request_says_steward_manager_and_nothing_else_of_ours(fake_registry):
    fake_registry.tags["steward-manager"] = ["0.2.0"]
    registry = Registry(fake_registry.transport)
    registry.resolve(IMAGE, "0.2.0", "x86_64")
    registry.tags(MANAGER)
    assert USER_AGENT == "steward-manager"
    for r in fake_registry.requests:
        assert r.headers["user-agent"] == "steward-manager"
        assert set(r.headers) <= {"host", "accept", "accept-encoding", "connection", "user-agent", "authorization"}


def test_tags_lists_the_repository_with_a_pull_token_for_it(fake_registry):
    fake_registry.tags["steward-manager"] = ["0.2.0", "0.3.0", "latest"]
    assert Registry(fake_registry.transport).tags(MANAGER) == ["0.2.0", "0.3.0", "latest"]
    token, listing = fake_registry.requests
    assert dict(token.url.params) == {"scope": "repository:steward-money/steward-manager:pull", "service": "ghcr.io"}
    assert listing.url.path == TAGS_PATH and dict(listing.url.params) == {"n": "1000"}
    assert listing.headers["authorization"] == f"Bearer {FakeRegistry.TOKEN}"


def test_tags_follows_the_next_page_on_the_same_path(fake_registry):
    fake_registry.tags["steward-manager"] = ["0.1.0", "0.1.1", "0.1.2", "0.2.0", "0.3.0"]
    fake_registry.page_size = 2
    assert Registry(fake_registry.transport).tags(MANAGER) == ["0.1.0", "0.1.1", "0.1.2", "0.2.0", "0.3.0"]
    pages = [r for r in fake_registry.requests if r.url.path == TAGS_PATH]
    assert [r.url.params.get("last") for r in pages] == [None, "0.1.1", "0.2.0"]


@pytest.mark.parametrize("link", [
    "<https://evil.example/v2/steward-money/steward-manager/tags/list?n=1000&last=b>",
    "<//evil.example/v2/steward-money/steward-manager/tags/list?last=b>",
    "</v2/steward-money/steward/tags/list?n=1000&last=b>",
    "</v2/steward-money/steward-manager/tags/list/../../steward/tags/list?last=b>",
    "<https://ghcr.io:8443/v2/steward-money/steward-manager/tags/list?last=b>",
    "<http://ghcr.io/v2/steward-money/steward-manager/tags/list?last=b>",
    "<https://alex@ghcr.io/v2/steward-money/steward-manager/tags/list?last=b>",
    "</v2/steward-money/steward-manager/tags/list?last=b&callback=https://evil.example>",
    "</v2/steward-money/steward-manager/tags/list?last=b#evil>",
])
def test_tag_pages_never_leave_the_registry(fake_registry, link):
    tag_page(fake_registry, httpx2.Response(200, json={"name": "steward-money/steward-manager", "tags": ["a", "b"]},
                                            headers={"Link": f'{link}; rel="next"'}))
    assert Registry(fake_registry.transport).tags(MANAGER) == ["a", "b"]
    assert {u.host for u in fake_registry.urls} == {"ghcr.io"}
    assert [r.url.path for r in fake_registry.requests] == ["/token", TAGS_PATH]


def test_tags_reads_at_most_ten_pages(fake_registry):
    link = f'<{TAGS_PATH}?n=1000&last=b>; rel="next"'
    tag_page(fake_registry, httpx2.Response(200, json={"tags": ["a", "b"]}, headers={"Link": link}))
    Registry(fake_registry.transport).tags(MANAGER)
    assert MAX_PAGES == 10
    assert len([r for r in fake_registry.requests if r.url.path == TAGS_PATH]) == 10


@pytest.mark.parametrize("body", [{"tags": "0.3.0"}, {"no": "tags"}, ["0.3.0"]])
def test_a_tag_list_of_another_shape_is_a_registry_error(fake_registry, body):
    tag_page(fake_registry, httpx2.Response(200, json=body))
    with pytest.raises(RegistryError):
        Registry(fake_registry.transport).tags(MANAGER)


def test_only_tags_in_the_registrys_shape_are_kept(fake_registry):
    tag_page(fake_registry, httpx2.Response(200, json={"tags": ["0.3.0", 3, None, "../x", "a" * 129, "-x"]}))
    assert Registry(fake_registry.transport).tags(MANAGER) == ["0.3.0"]


@pytest.mark.parametrize("image", ["ghcr.io/someone/steward-manager", "docker.io/steward-money/steward-manager",
                                   "ghcr.io/steward-money/../x"])
def test_tags_lists_only_a_steward_money_repository(fake_registry, image):
    with pytest.raises(ValueError):
        Registry(fake_registry.transport).tags(image)
    assert fake_registry.requests == []
