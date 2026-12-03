"""The manager's signature check (simple install 3a): cosign, offline against the bundled trust root, must find this
exact digest signed by the release workflow on this release's tag. cosign is always a fake `run` in tests.

What cosign prints is not made up here. tests/fixtures/cosign/verify_0_1_2.json is cosign v3.1.4's own stdout, byte
for byte, for the published and signed ghcr.io/steward-money/steward 0.1.2 index, asked with verify.py's flags in the
manager's image. It is from the `install` job of the real-Docker pass's CI run of 2026-11-30 UTC on commit cc040e77,
the line "signature: cosign, with the window's flags and its baked trust root, verifies 0.1.2's index offline". It is
a public signature's payload. A made-up payload stood here before, with the
bare repository as docker-reference, and verify refused every release cosign accepted
(docs/superpowers/audits/2026-11-29-real-docker-pass.md)."""
import copy
import json
import subprocess
from pathlib import Path
from subprocess import CompletedProcess

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from steward_manager.release import IDENTITY_PREFIX, ISSUER
from steward_manager.verify import COSIGN, TRUSTED_ROOT, NotSigned, verify
from tests.manager_fakes import fake_verify

IMAGE = "ghcr.io/steward-money/steward"
REAL = (Path(__file__).parent / "fixtures/cosign/verify_0_1_2.json").read_text()      # see the docstring
REAL_DIGEST = "sha256:a63a8ebb86c839fcf29772354980ec3c7c0efc67ffdafe80176cd1ee5e3fac05"
DIGEST = "sha256:" + "b" * 64
GOOD = REAL.replace(REAL_DIGEST, DIGEST)        # the real answer's shape, for the digest the other tests ask about
OTHER = "sha256:" + "c" * 64
BOTH_FORMS = (IMAGE, f"{IMAGE}@{DIGEST}")


def cosign_says(code: int, out: str, err: str = ""):
    return lambda argv, **kw: CompletedProcess(argv, code, out, err)


def answer(change) -> str:
    """cosign's real answer for DIGEST with one thing changed: `change` is given the one item, to edit in place."""
    items = json.loads(GOOD)
    change(items[0])
    return json.dumps(items)


def reference(value) -> str:
    return answer(lambda item: item["critical"]["identity"].__setitem__("docker-reference", value))


def test_verify_names_the_exact_release_identity_and_the_digest():
    seen = []
    verify(IMAGE, DIGEST, "v0.2.0", run=lambda a, **k: seen.append((a, k)) or CompletedProcess(a, 0, GOOD, ""))
    argv, kw = seen[0]
    assert argv[argv.index("--certificate-identity") + 1] == IDENTITY_PREFIX + "v0.2.0"
    assert argv[-1] == f"ghcr.io/steward-money/steward@{DIGEST}" and "--offline=true" in argv
    assert kw["stdin"] is subprocess.DEVNULL and set(kw["env"]) == {"PATH", "HOME"}
    assert argv == [COSIGN, "verify", "--offline=true", "--trusted-root", str(TRUSTED_ROOT),
                    "--certificate-identity", IDENTITY_PREFIX + "v0.2.0", "--certificate-oidc-issuer", ISSUER,
                    f"{IMAGE}@{DIGEST}"]
    assert kw["env"]["HOME"] == "/tmp" and kw["timeout"] == 90 and kw.get("shell", False) is False
    assert "--certificate-identity-regexp" not in argv


def test_what_cosign_really_prints_for_the_signed_0_1_2_is_accepted():
    assert REAL.count(REAL_DIGEST) == 2 and f'"docker-reference":"{IMAGE}@{REAL_DIGEST}"' in REAL
    verify(IMAGE, REAL_DIGEST, "v0.1.2", run=cosign_says(0, REAL))
    verify(IMAGE, DIGEST, "v0.2.0", run=cosign_says(0, GOOD))


def test_the_bare_repository_is_accepted_as_the_reference_too():
    verify(IMAGE, DIGEST, "v0.2.0", run=cosign_says(0, reference(IMAGE)))


def test_two_items_both_for_this_digest_pass():
    item = json.loads(GOOD)[0]
    verify(IMAGE, DIGEST, "v0.2.0", run=cosign_says(0, json.dumps([item, item])))
    verify(IMAGE, DIGEST, "v0.2.0", run=cosign_says(0, json.dumps([item, json.loads(reference(IMAGE))[0]])))


REFUSED_REFERENCES = [
    # another repository
    "ghcr.io/someone/steward", f"ghcr.io/someone/steward@{DIGEST}",
    "ghcr.io/steward-money/steward-proxy", f"ghcr.io/steward-money/steward-proxy@{DIGEST}",
    # this repository, another digest
    f"{IMAGE}@{OTHER}", f"{IMAGE}@{REAL_DIGEST}",
    # a tag
    f"{IMAGE}:0.2.0", f"{IMAGE}:latest", f"{IMAGE}:0.2.0@{DIGEST}", f"{IMAGE}@{DIGEST}:0.2.0",
    # something before or after
    f"{IMAGE}-evil@{DIGEST}", f"{IMAGE}-evil", f"evil.example/{IMAGE}@{DIGEST}", f"x{IMAGE}@{DIGEST}",
    f"{IMAGE}/evil@{DIGEST}", f"{IMAGE}@{DIGEST}x", f"{IMAGE}@{DIGEST}0", f"{IMAGE}@{DIGEST}@{DIGEST}",
    f"{IMAGE}@{DIGEST} ", f" {IMAGE}@{DIGEST}", f"{IMAGE}@{DIGEST}\n", f"{IMAGE}\n", f"{IMAGE}@{DIGEST}\x00",
    # nearly the digest, nearly the repository
    f"{IMAGE}@", f"{IMAGE}@{DIGEST[:-1]}", f"{IMAGE}@{DIGEST.upper()}", f"{IMAGE}@SHA256:{DIGEST[7:]}",
    f"{IMAGE}@sha512:{DIGEST[7:]}", f"{IMAGE.upper()}@{DIGEST}", f"GHCR.IO/steward-money/steward@{DIGEST}",
    f"docker://{IMAGE}@{DIGEST}", f"https://{IMAGE}@{DIGEST}", f"ghcr.io:443/steward-money/steward@{DIGEST}",
    f"ghcr.io./steward-money/steward@{DIGEST}", f"ghcr.io/steward-money//steward@{DIGEST}",
    f"ghcr.io/steward‐money/steward@{DIGEST}", f"{IMAGE}＠{DIGEST}", DIGEST, f"@{DIGEST}", "",
    # not a string
    None, 1, True, [f"{IMAGE}@{DIGEST}"], {"docker-reference": IMAGE}, [IMAGE, f"{IMAGE}@{DIGEST}"],
]


@pytest.mark.parametrize("value", REFUSED_REFERENCES, ids=repr)
def test_a_reference_that_is_not_one_of_the_two_exact_forms_is_refused(value):
    with pytest.raises(NotSigned):
        verify(IMAGE, DIGEST, "v0.2.0", run=cosign_says(0, reference(value)))


def _put_in(right: str, at: int, put: str) -> str:
    at %= len(right) + 1
    return right[:at] + put + right[at:]


def _take_out(right: str, at: int) -> str:
    at %= len(right)
    return right[:at] + right[at + 1:]


@given(st.one_of(
    st.text(),
    st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789./-_:@", max_size=120),
    # near misses: one of the two right answers with something put in or taken out, and a repository with a digest
    st.builds(_put_in, st.sampled_from(BOTH_FORMS), st.integers(min_value=0), st.text(min_size=1, max_size=3)),
    st.builds(_take_out, st.sampled_from(BOTH_FORMS), st.integers(min_value=0)),
    st.builds(lambda repo, sep, hexes: f"{repo}{sep}sha256:{hexes}",
              st.sampled_from([IMAGE, IMAGE + "-evil", "ghcr.io/someone/steward"]),
              st.sampled_from(["@", ":", "@@", ""]), st.text(alphabet="0123456789abcdef", min_size=60, max_size=68)),
))
@example(IMAGE)
@example(f"{IMAGE}@{DIGEST}")
@example(f"{IMAGE}@{OTHER}")
@example(f"{IMAGE}-evil@{DIGEST}")
@example(f"{IMAGE}@{DIGEST}x")
def test_no_reference_but_the_repository_or_the_repository_at_this_digest_passes(value):
    """The property: whatever string cosign's answer names as docker-reference, verify passes exactly when it is the
    repository asked about, or that repository, `@`, and the digest asked about."""
    try:
        verify(IMAGE, DIGEST, "v0.2.0", run=cosign_says(0, reference(value)))
        passed = True
    except NotSigned:
        passed = False
    assert passed is (value in BOTH_FORMS)


def _a_second_reference(item):
    item["critical"]["identity"] = {"docker-reference": f"{IMAGE}@{DIGEST}",
                                    "docker-reference-2": "ghcr.io/someone/steward"}


CHANGED = {
    "another digest in image": lambda i: i["critical"]["image"].__setitem__("docker-manifest-digest", OTHER),
    "another digest in image, the reference bare": lambda i: i["critical"].update(
        image={"docker-manifest-digest": OTHER}, identity={"docker-reference": IMAGE}),
    "a digest that only starts like this one": lambda i: i["critical"]["image"].__setitem__(
        "docker-manifest-digest", DIGEST + "0"),
    "the digest in a list": lambda i: i["critical"]["image"].__setitem__("docker-manifest-digest", [DIGEST]),
    "no digest": lambda i: i["critical"]["image"].clear(),
    "no reference": lambda i: i["critical"]["identity"].clear(),
    "no image": lambda i: i["critical"].pop("image"),
    "no identity": lambda i: i["critical"].pop("identity"),
    "no type": lambda i: i["critical"].pop("type"),
    "another type": lambda i: i["critical"].__setitem__("type", "https://example.com/attestation/v1"),
    "more in identity": _a_second_reference,
    "more in image": lambda i: i["critical"]["image"].__setitem__("docker-manifest-digest-2", OTHER),
    "more in critical": lambda i: i["critical"].__setitem__("unless", {"docker-reference": "ghcr.io/someone/steward"}),
    "critical is a list": lambda i: i.__setitem__("critical", [i["critical"]]),
    "critical is empty": lambda i: i["critical"].clear(),
    "no critical": lambda i: i.pop("critical"),
    "more beside critical": lambda i: i.__setitem__("critical-2", copy.deepcopy(i["critical"])),
}


@pytest.mark.parametrize("change", CHANGED.values(), ids=list(CHANGED))
def test_an_answer_with_a_field_changed_missing_or_added_is_refused(change):
    with pytest.raises(NotSigned):
        verify(IMAGE, DIGEST, "v0.2.0", run=cosign_says(0, answer(change)))


def test_annotations_under_optional_change_nothing():
    """`optional` is where cosign puts a signature's annotations (`cosign sign -a`). They are no part of which image
    was signed, so they are not read."""
    for change in (lambda i: i.__setitem__("optional", {"note": "x"}), lambda i: i.__setitem__("optional", None),
                   lambda i: i.__setitem__("optional", "ghcr.io/someone/steward"), lambda i: i.pop("optional")):
        verify(IMAGE, DIGEST, "v0.2.0", run=cosign_says(0, answer(change)))


@pytest.mark.parametrize("out", [
    GOOD.replace('"docker-reference":', '"docker-reference":"ghcr.io/someone/steward","docker-reference":', 1),
    GOOD.replace('"docker-reference":', f'"docker-reference":"{IMAGE}","docker-reference":', 1),
    GOOD.replace('"docker-manifest-digest":', f'"docker-manifest-digest":"{OTHER}","docker-manifest-digest":', 1),
    GOOD.replace('{"critical":', '{"critical":{},"critical":', 1),
])
def test_a_key_given_twice_is_refused(out):
    """JSON lets a key come twice and readers disagree on which one counts, so an answer that does it is not read."""
    assert out != GOOD and json.loads(out) == json.loads(GOOD)      # Python's own reading keeps the last, the good one
    with pytest.raises(NotSigned):
        verify(IMAGE, DIGEST, "v0.2.0", run=cosign_says(0, out))


@pytest.mark.parametrize("code, out", [(1, GOOD), (1, REAL), (0, ""), (0, "[]"), (0, "not json"), (0, "null"),
                                       (0, REAL),                               # a real signature, of another digest
                                       (0, GOOD.replace("b" * 64, "c" * 64)),
                                       (0, GOOD.replace("steward-money/steward", "someone/steward")),
                                       (0, GOOD.replace("steward-money/steward", "steward-money/steward-proxy")),
                                       (0, json.dumps(json.loads(GOOD)[0])),
                                       (0, json.dumps({"0": json.loads(GOOD)[0]})),
                                       (0, json.dumps([{"critical": {}}])),
                                       (0, json.dumps([None])),
                                       (0, json.dumps([json.loads(GOOD)])),
                                       (0, json.dumps([json.loads(GOOD)[0], "x"])),
                                       (0, json.dumps([json.loads(GOOD)[0],
                                                       json.loads(GOOD.replace("b" * 64, "c" * 64))[0]])),
                                       (0, json.dumps([json.loads(GOOD)[0],
                                                       json.loads(reference(f"{IMAGE}-evil@{DIGEST}"))[0]]))])
def test_verify_refuses_anything_but_this_digest_signed_by_this_release(code, out):
    with pytest.raises(NotSigned):
        verify(IMAGE, DIGEST, "v0.2.0", run=cosign_says(code, out))


def test_a_cosign_that_hangs_is_not_signed():
    from steward_manager.verify import TimedOut

    def hangs(argv, **kw):
        raise subprocess.TimeoutExpired(argv, kw["timeout"])

    with pytest.raises(NotSigned) as e:
        verify(IMAGE, DIGEST, "v0.2.0", run=hangs, timeout_s=1)
    assert type(e.value) is TimedOut            # nothing from it may run; and it is told from a wrong signature
    for code, out in ((1, ""), (0, "[]")):
        with pytest.raises(NotSigned) as e:
            verify(IMAGE, DIGEST, "v0.2.0", run=cosign_says(code, out))
        assert type(e.value) is NotSigned


def test_a_missing_cosign_is_not_signed():
    def missing(argv, **kw):
        raise FileNotFoundError(2, "No such file or directory", argv[0])

    with pytest.raises(NotSigned):
        verify(IMAGE, DIGEST, "v0.2.0", run=missing)


@pytest.mark.parametrize("image, digest, tag", [
    (IMAGE, "sha256:" + "b" * 63, "v0.2.0"),
    (IMAGE, DIGEST, "v0.2.0 --insecure-ignore-tlog"),
    (IMAGE, DIGEST, "0.2.0"),
    ("--certificate-identity-regexp=.*", DIGEST, "v0.2.0"),
    (IMAGE + ":0.2.0", DIGEST, "v0.2.0"),
])
def test_arguments_that_are_not_a_repository_a_digest_and_a_release_tag_are_refused_before_cosign(image, digest, tag):
    ran = []
    with pytest.raises(ValueError):
        verify(image, digest, tag, run=lambda a, **k: ran.append(a))
    assert ran == []


def test_the_fake_records_each_check_and_refuses_when_told_to():
    passes, fails = fake_verify(True), fake_verify(False)
    passes(IMAGE, DIGEST, "v0.2.0")
    with pytest.raises(NotSigned):
        fails(IMAGE, DIGEST, "v0.2.0")
    assert passes.calls == fails.calls == [(IMAGE, DIGEST, "v0.2.0")]
