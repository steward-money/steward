"""scripts/image_digests.sh and the release.yml steps that run it. The image jobs hand on the digest each build pushed
(an artifact per image and platform); with sbom and provenance on, each is a one-platform index holding the image and
its attestation. `check` reads both by digest and checks the index imagetools would make from them (a dry run) before
any tag moves, and prints that index's digest. `verify` reads a tag once and refuses unless its bytes hash to that
digest and it holds exactly this run's entries; `confirm` reads a tag once and refuses unless its bytes hash to it.
A stub docker first on PATH serves canned manifests by ref, joins and copies them for `imagetools create`, and logs
every call; jq is the real one. The workflow's steps run here too, with stub docker and cosign, so a version tag is
shown to move only after every image is checked and signed, and a signature only after its index verifies."""
import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "image_digests.sh"
RELEASE = ROOT / ".github" / "workflows" / "release.yml"
REGISTRY = "ghcr.io/steward-money"
IMAGES = ["steward", "steward-proxy", "steward-gateway"]
IMAGE = f"{REGISTRY}/steward"
VERSION = "0.2.0"
REF = f"{IMAGE}:{VERSION}"
RUN_TAG = "run-4242-1"
INDEX_TYPE = "application/vnd.oci.image.index.v1+json"
MANIFEST_TYPE = "application/vnd.oci.image.manifest.v1+json"

pytestmark = pytest.mark.skipif(not shutil.which("jq") or not shutil.which("bash") or not shutil.which("sha256sum"),
                                reason="needs bash, jq and sha256sum")


def sha(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()


def image_entry(platform: str, digest: str) -> dict:
    os_, arch, *variant = platform.split("/")
    return {"mediaType": MANIFEST_TYPE, "digest": digest, "size": 1234,
            "platform": {"architecture": arch, "os": os_, **({"variant": variant[0]} if variant else {})}}


def attestation(of: str) -> dict:
    return {"mediaType": MANIFEST_TYPE, "digest": sha(f"attestation of {of}"), "size": 567,
            "annotations": {"vnd.docker.reference.digest": of, "vnd.docker.reference.type": "attestation-manifest"},
            "platform": {"architecture": "unknown", "os": "unknown"}}


def index_of(entries: list[dict]) -> dict:
    return {"schemaVersion": 2, "mediaType": INDEX_TYPE, "manifests": entries}


def raw(doc) -> bytes:
    """Manifest bytes as a registry holds them; the digest is the sha256 of exactly these."""
    return json.dumps(doc, indent=2).encode()


def digest_of(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


class Build:
    """What one image job pushed: the platform image, its attestation, and the one-platform index over both."""

    def __init__(self, image: str, arch: str):
        self.platform = f"linux/{arch}"
        self.image = sha(f"{image} {arch} image")
        self.entries = [image_entry(self.platform, self.image), attestation(self.image)]
        self.bytes = raw(index_of(self.entries))
        self.digest = digest_of(self.bytes)


def builds(image: str = IMAGE) -> dict[str, Build]:
    return {arch: Build(image, arch) for arch in ("amd64", "arm64")}


def joined(b: dict[str, Build]) -> dict:
    return index_of(b["amd64"].entries + b["arm64"].entries)


def same_entries_other_bytes(b: dict[str, Build]) -> dict:
    """Indexes with exactly this run's (platform, digest) entries, but other bytes, so another digest."""
    def att_to_arm64(doc):
        doc["manifests"][1]["annotations"]["vnd.docker.reference.digest"] = b["arm64"].image
        return doc

    def tiny_with_urls(doc):
        doc["manifests"][0].update(size=1, urls=["https://elsewhere.example/blob"])
        return doc

    def manifest_list(doc):
        doc["mediaType"] = "application/vnd.docker.distribution.manifest.list.v2+json"
        return doc

    def source_elsewhere(doc):
        doc["annotations"] = {"org.opencontainers.image.source": "https://github.com/someone-else/other"}
        return doc

    return {f.__name__: f(json.loads(json.dumps(joined(b)))) for f in
            (source_elsewhere, att_to_arm64, tiny_with_urls, manifest_list)}


VARIANTS = list(same_entries_other_bytes(builds()))

DOCKER = """#!/bin/sh
printf '%s\\n' "$*" >> "$STUB_DIR/docker.log"
printf 'docker %s\\n' "$*" >> "$STUB_DIR/all.log"
key() { printf '%s' "$1" | tr '/:@' '___'; }
if [ "$#" -eq 5 ] && [ "$1 $2 $3 $5" = "buildx imagetools inspect --raw" ]; then
  f="$STUB_DIR/raw/$(key "$4")"
  [ -f "$f" ] || { echo "ERROR: $4: not found" >&2; exit 1; }
  cat "$f"
  exit 0
fi
if [ "$#" -eq 6 ] && [ "$1 $2 $3 $4" = "buildx imagetools create --dry-run" ]; then
  f="$STUB_DIR/dry/$(key "${5%@*}")"
  [ -f "$f" ] || { echo "ERROR: no dry run for $5" >&2; exit 1; }
  cat "$f"
  [ -f "$STUB_DIR/dry-no-newline" ] || echo
  exit 0
fi
if [ "$1 $2 $3 $4" = "buildx imagetools create -t" ]; then
  # Pushes, the way buildx does: two sources are joined (the dry run's index), one is copied byte for byte. A file in
  # repoint/ stands for someone moving that tag to other bytes straight after.
  shift 3
  tags=""
  while [ "$1" = "-t" ]; do tags="$tags $2"; shift 2; done
  case "$#" in
    1) src="$STUB_DIR/raw/$(key "$1")" ;;
    2) src="$STUB_DIR/dry/$(key "${1%@*}")" ;;
    *) echo "docker stub: $# sources" >&2; exit 65 ;;
  esac
  [ -f "$src" ] || { echo "ERROR: $1: not found" >&2; exit 1; }
  d="sha256:$(sha256sum "$src" | cut -d' ' -f1)"
  for t in $tags; do
    cp "$src" "$STUB_DIR/raw/$(key "${t%:*}@$d")"
    cp "$src" "$STUB_DIR/raw/$(key "$t")"
    [ ! -f "$STUB_DIR/repoint/$(key "$t")" ] || cp "$STUB_DIR/repoint/$(key "$t")" "$STUB_DIR/raw/$(key "$t")"
  done
  exit 0
fi
echo "docker stub: unexpected $*" >&2
exit 64
"""
COSIGN = """#!/bin/sh
printf '%s\\n' "$*" >> "$STUB_DIR/cosign.log"
printf 'cosign %s\\n' "$*" >> "$STUB_DIR/all.log"
cat > /dev/null
[ ! -f "$STUB_DIR/cosign-fails" ] || { echo "cosign: rekor unavailable" >&2; exit 1; }
"""   # reads its stdin to the end, so a loop that lets cosign read the digest list signs only the first


def key(ref: str) -> str:
    return ref.replace("/", "_").replace(":", "_").replace("@", "_")


class Registry:
    """A stub docker and cosign first on PATH, and the manifests docker serves, by ref."""

    def __init__(self, tmp_path: Path):
        self.dir = tmp_path
        self.bin = tmp_path / "bin"
        self.bin.mkdir(exist_ok=True)
        for name, text in (("docker", DOCKER), ("cosign", COSIGN)):
            (self.bin / name).write_text(text)
            (self.bin / name).chmod(0o755)
        for d in ("raw", "dry", "repoint"):
            (tmp_path / d).mkdir(exist_ok=True)

    def put(self, ref: str, data: bytes):
        (self.dir / "raw" / key(ref)).write_bytes(data)

    def get(self, ref: str) -> bytes | None:
        path = self.dir / "raw" / key(ref)
        return path.read_bytes() if path.exists() else None

    def repoint(self, ref: str, data: bytes):
        (self.dir / "repoint" / key(ref)).write_bytes(data)

    def release(self, image: str = IMAGE, tagged: dict | None = None, dry: dict | None = None,
                tag: bool = True) -> dict[str, Build]:
        """Both builds of an image pushed by digest and the dry run that joins them; with tag, the version tag on that
        index too. tagged and dry replace the index on the tag and the dry run's."""
        b = builds(image)
        for build in b.values():
            self.put(f"{image}@{build.digest}", build.bytes)
        (self.dir / "dry" / key(image)).write_bytes(raw(dry if dry is not None else joined(b)))
        if tag:
            self.put(f"{image}:{VERSION}", raw(tagged if tagged is not None else joined(b)))
        return b

    def expected(self, image: str = IMAGE) -> str:
        """The digest of the index the dry run says imagetools would push."""
        return digest_of((self.dir / "dry" / key(image)).read_bytes())

    def env(self, **extra) -> dict:
        return {"PATH": f"{self.bin}:{os.environ['PATH']}", "STUB_DIR": str(self.dir), "LANG": "C.UTF-8", **extra}

    def log(self, name: str) -> list[str]:
        path = self.dir / f"{name}.log"
        return path.read_text().splitlines() if path.exists() else []


def run(reg: Registry, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([shutil.which("bash"), str(SCRIPT), *args], capture_output=True, text=True, timeout=20,
                          env=reg.env())


def verify(reg: Registry, b: dict[str, Build], ref: str = REF, index: str | None = None) -> subprocess.CompletedProcess:
    return run(reg, "verify", ref, b["amd64"].digest, b["arm64"].digest, index or reg.expected(ref.rsplit(":", 1)[0]))


def check(reg: Registry, b: dict[str, Build], image: str = IMAGE) -> subprocess.CompletedProcess:
    return run(reg, "check", image, b["amd64"].digest, b["arm64"].digest)


def refused(out: subprocess.CompletedProcess) -> bool:
    return out.returncode == 1 and out.stdout == "" and out.stderr.startswith("image_digests: ")


def test_the_script_is_executable_bash_that_stops_on_the_first_failure():
    text = SCRIPT.read_text()
    assert text.startswith("#!/usr/bin/env bash\n") and os.access(SCRIPT, os.X_OK)
    assert "\nset -euo pipefail\n" in text


def test_verify_lists_the_index_then_each_platform(tmp_path):
    reg = Registry(tmp_path)
    b = reg.release()
    out = verify(reg, b)
    assert out.returncode == 0, out.stderr
    assert out.stdout.splitlines() == [f"{REF} {digest_of(reg.get(REF))}", f"{REF} {b['amd64'].image} linux/amd64",
                                       f"{REF} {b['arm64'].image} linux/arm64"]
    assert digest_of(reg.get(REF)) == reg.expected()


def test_verify_reads_the_tag_once_and_everything_else_by_digest(tmp_path):
    """The index digest is the sha256 of the bytes it checked, from one read: a second lookup of the tag could answer
    with another index."""
    reg = Registry(tmp_path)
    b = reg.release()
    assert verify(reg, b).returncode == 0
    calls = reg.log("docker")
    assert [c for c in calls if f" {REF} " in f" {c} "] == [f"buildx imagetools inspect {REF} --raw"]
    assert sorted(c for c in calls if c != f"buildx imagetools inspect {REF} --raw") == sorted(
        f"buildx imagetools inspect {IMAGE}@{x.digest} --raw" for x in b.values())
    assert not any("--format" in c for c in calls)


@pytest.mark.parametrize("variant", VARIANTS)
def test_verify_refuses_this_runs_entries_in_bytes_that_arent_the_checked_index(tmp_path, variant):
    """Someone who moves the tag between create and verify, to an index with the same entries but other bytes (an
    annotation naming another repo, an attestation pointed at the other image, a descriptor with urls, a Docker
    manifest list), doesn't get that index signed: its digest isn't the one check took from the dry run."""
    reg = Registry(tmp_path)
    b = builds()
    reg.release(tagged=same_entries_other_bytes(b)[variant])
    out = verify(reg, b)
    assert refused(out), (out.returncode, out.stdout, out.stderr)
    assert reg.expected() in out.stderr


def test_verify_prints_amd64_first_whatever_the_index_order(tmp_path):
    reg = Registry(tmp_path)
    b = builds()
    reordered = index_of(b["arm64"].entries[::-1] + b["amd64"].entries[::-1])
    reg.release(tagged=reordered, dry=reordered)
    out = verify(reg, b)
    assert out.returncode == 0, out.stderr
    assert [line.split()[2] for line in out.stdout.splitlines()[1:]] == ["linux/amd64", "linux/arm64"]


def test_verify_reads_arm64_v8_as_arm64(tmp_path):
    """containerd counts linux/arm64/v8 as linux/arm64; buildx can write either."""
    reg = Registry(tmp_path)
    b = builds()
    entries = [dict(e, platform=dict(e["platform"], variant="v8")) if e["digest"] == b["arm64"].image else e
               for e in joined(b)["manifests"]]
    reg.release(tagged=index_of(entries), dry=index_of(entries))
    out = verify(reg, b)
    assert out.returncode == 0, out.stderr
    assert out.stdout.splitlines()[2] == f"{REF} {b['arm64'].image} linux/arm64"


def tagged_cases():
    """(name, index) for indexes whose entries aren't exactly this run's. b is this run's builds of IMAGE."""
    b = builds()
    a, r = b["amd64"].entries, b["arm64"].entries
    other = Build(f"{REGISTRY}/elsewhere", "arm64")
    return {
        "missing arm64": index_of(a),
        "missing amd64": index_of(r),
        "extra platform": index_of(a + r + [image_entry("linux/arm/v7", sha("v7"))]),
        "doubled amd64": index_of(a + a + r),
        "swapped platform digests": index_of([image_entry("linux/amd64", b["arm64"].image), a[1],
                                              image_entry("linux/arm64", b["amd64"].image), r[1]]),
        "another run's arm64": index_of(a + other.entries),
        "a foreign attestation": index_of(a + r + [attestation(sha("someone else"))]),
        "an attestation dropped": index_of(a + r[:1]),
        "amd64/v3": index_of([dict(a[0], platform={"architecture": "amd64", "os": "linux", "variant": "v3"}), a[1]]
                             + r),
        "a platform digest that isn't sha256": index_of(a + [dict(r[0], digest="sha256:not-hex"), r[1]]),
        "empty": index_of([]),
        "one manifest, not an index": image_entry("linux/amd64", b["amd64"].image),
    }


@pytest.mark.parametrize("case", list(tagged_cases()))
def test_verify_refuses_an_index_that_isnt_exactly_this_runs_two_platforms(tmp_path, case):   # Review Focus 3
    """The entry check stands on its own, too: here the index digest handed in is the wrong index's own."""
    reg = Registry(tmp_path)
    b = reg.release(tagged=tagged_cases()[case])
    out = verify(reg, b, index=digest_of(reg.get(REF)))
    assert refused(out), (out.returncode, out.stdout, out.stderr)
    assert "linux/amd64" in out.stderr and "linux/arm64" in out.stderr
    assert refused(verify(reg, b))                                            # and by its bytes


def test_check_prints_the_digest_of_the_index_imagetools_would_push_and_moves_nothing(tmp_path):
    reg = Registry(tmp_path)
    b = reg.release(tag=False)
    out = check(reg, b)
    assert out.returncode == 0, out.stderr
    assert out.stdout == f"{digest_of(raw(joined(b)))}\n"                    # the dry run less buildx's newline
    calls = reg.log("docker")
    assert sorted(calls) == sorted([f"buildx imagetools inspect {IMAGE}@{b['amd64'].digest} --raw",
                                    f"buildx imagetools inspect {IMAGE}@{b['arm64'].digest} --raw",
                                    f"buildx imagetools create --dry-run {IMAGE}@{b['amd64'].digest} "
                                    f"{IMAGE}@{b['arm64'].digest}"])
    assert not any(" -t " in c or f"{IMAGE}:" in c for c in calls)


def test_check_refuses_a_dry_run_without_the_newline_buildx_adds(tmp_path):
    """Without it the bytes buildx would push aren't known exactly, so neither is the digest to sign."""
    reg = Registry(tmp_path)
    b = reg.release(tag=False)
    (tmp_path / "dry-no-newline").touch()
    assert refused(check(reg, b))


@pytest.mark.parametrize("case", list(tagged_cases()))
def test_check_refuses_a_join_that_isnt_exactly_this_runs_two_platforms(tmp_path, case):
    """The dry run is the index imagetools would push; it is checked before any tag moves."""
    reg = Registry(tmp_path)
    b = reg.release(dry=tagged_cases()[case])
    assert refused(check(reg, b))


def test_check_refuses_digests_handed_on_under_the_wrong_platform(tmp_path):
    reg = Registry(tmp_path)
    b = reg.release()
    out = run(reg, "check", IMAGE, b["arm64"].digest, b["amd64"].digest)
    assert refused(out) and "linux/amd64" in out.stderr


def test_check_refuses_one_digest_for_both_platforms(tmp_path):
    reg = Registry(tmp_path)
    b = reg.release()
    out = run(reg, "check", IMAGE, b["amd64"].digest, b["amd64"].digest)
    assert refused(out) and "same" in out.stderr
    assert reg.log("docker") == []


def test_check_refuses_bytes_that_arent_the_digest_asked_for(tmp_path):
    """A registry (or a cache in front of it) that answers a digest with other bytes is refused."""
    reg = Registry(tmp_path)
    b = reg.release()
    reg.put(f"{IMAGE}@{b['arm64'].digest}", Build(f"{REGISTRY}/elsewhere", "arm64").bytes)
    out = check(reg, b)
    assert refused(out) and b["arm64"].digest in out.stderr


@pytest.mark.parametrize("entries", [
    lambda b: b["amd64"].entries + b["arm64"].entries,                       # two images in one build
    lambda b: [b["amd64"].entries[1]],                                       # an attestation and no image
    lambda b: [image_entry("linux/amd64", sha("x")), image_entry("linux/amd64", sha("y"))],
])
def test_check_refuses_a_build_that_isnt_one_image_and_its_attestations(tmp_path, entries):
    reg = Registry(tmp_path)
    b = reg.release()
    data = raw(index_of(entries(b)))
    bad = digest_of(data)
    reg.put(f"{IMAGE}@{bad}", data)
    assert refused(run(reg, "check", IMAGE, bad, b["arm64"].digest))


def test_check_refuses_a_build_that_isnt_an_index(tmp_path):
    reg = Registry(tmp_path)
    b = reg.release()
    data = raw(image_entry("linux/amd64", sha("x")))
    reg.put(f"{IMAGE}@{digest_of(data)}", data)
    assert refused(run(reg, "check", IMAGE, digest_of(data), b["arm64"].digest))


BAD_DIGESTS = ["", "null", "sha256:abc", "sha256:" + "A" * 64, "sha256:" + "a" * 64 + "\n", "a" * 64,
               "sha512:" + "a" * 128]


@pytest.mark.parametrize("digest", BAD_DIGESTS)
def test_every_mode_refuses_a_digest_that_isnt_sha256(tmp_path, digest):
    reg = Registry(tmp_path)
    b = reg.release()
    good = reg.expected()
    assert refused(run(reg, "check", IMAGE, digest, b["arm64"].digest))
    assert refused(run(reg, "verify", REF, b["amd64"].digest, digest, good))
    assert refused(run(reg, "verify", REF, b["amd64"].digest, b["arm64"].digest, digest))
    assert refused(run(reg, "confirm", REF, digest))
    assert reg.log("docker") == []


def test_check_and_verify_refuse_when_docker_fails(tmp_path):
    reg = Registry(tmp_path)
    b = builds()                                                             # nothing pushed
    assert check(reg, b).returncode != 0 and check(reg, b).stdout == ""
    out = run(reg, "verify", REF, b["amd64"].digest, b["arm64"].digest, sha("x"))
    assert out.returncode != 0 and out.stdout == ""


def test_confirm_passes_a_tag_whose_bytes_are_the_index_and_reads_it_once(tmp_path):
    reg = Registry(tmp_path)
    reg.release()
    out = run(reg, "confirm", REF, reg.expected())
    assert out.returncode == 0 and out.stdout == "", out.stderr
    assert reg.log("docker") == [f"buildx imagetools inspect {REF} --raw"]


@pytest.mark.parametrize("variant", VARIANTS)
def test_confirm_refuses_a_tag_with_other_bytes(tmp_path, variant):
    reg = Registry(tmp_path)
    reg.release(tagged=same_entries_other_bytes(builds())[variant])
    assert refused(run(reg, "confirm", REF, reg.expected()))


D1, D2, D3 = ("sha256:" + c * 64 for c in "abc")


@pytest.mark.parametrize("args", [[], ["verify", REF], ["check", IMAGE, D1],
                                  ["sign", REF, D1, D2],
                                  ["verify", REF, D1, D2],                                   # no index digest
                                  ["verify", IMAGE, D1, D2, D3],                             # no tag
                                  ["check", REF, D1, D2],                                    # a tag
                                  ["check", IMAGE, D1, D2, D3],
                                  ["verify", f"{IMAGE}@{D3}", D1, D2, D3],
                                  ["confirm", REF], ["confirm", IMAGE, D1], ["confirm", REF, D1, D2]])
def test_the_script_needs_a_mode_a_ref_and_its_digests(tmp_path, args):
    reg = Registry(tmp_path)
    out = run(reg, *args)
    assert out.returncode != 0 and out.stdout == "" and "usage" in out.stderr
    assert reg.log("docker") == []


# The release.yml steps, run as Actions runs them (bash -e), with the env the workflow gives them.

def job_steps(job: str) -> list[dict]:
    return yaml.safe_load(RELEASE.read_text())["jobs"][job]["steps"]


def step(job: str, name: str) -> dict:
    return next(s for s in job_steps(job) if s.get("name") == name)


EXPORT = "Export the digest"
CHECK = "Check every image's platform digests before any tag moves"
SIGN = "Sign every image's index and platforms by digest, keyless, before any version tag moves"
MOVE = "Move the version tags to the signed indexes"


def run_step(reg: Registry, job: str, name: str, cwd: Path, **env) -> subprocess.CompletedProcess:
    s = step(job, name)
    return subprocess.run([shutil.which("bash"), "-e", "-c", s["run"]], capture_output=True, text=True, timeout=60,
                          cwd=cwd, env=reg.env(RUNNER_TEMP=str(reg.dir), **env))


def checkout(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    shutil.copy2(SCRIPT, repo / "scripts" / "image_digests.sh")
    return repo


def test_the_export_step_hands_on_a_sha256_digest(tmp_path):
    reg = Registry(tmp_path)
    digest = "sha256:" + "0123456789abcdef" * 4
    out = run_step(reg, "image", EXPORT, tmp_path, DIGEST=digest)
    assert out.returncode == 0, out.stderr
    assert [p.name for p in (tmp_path / "digests").iterdir()] == [digest.removeprefix("sha256:")]


@pytest.mark.parametrize("digest", ["", "sha256:", "sha256:abc", "sha256:" + "A" * 64, "sha256:" + "a" * 63,
                                    "a" * 64, "sha256:" + "a" * 64 + "/x", "sha256:../" + "a" * 61])
def test_the_export_step_refuses_a_digest_that_isnt_sha256(tmp_path, digest):
    reg = Registry(tmp_path)
    out = run_step(reg, "image", EXPORT, tmp_path, DIGEST=digest)
    assert out.returncode != 0 and "sha256" in out.stderr
    assert not (tmp_path / "digests").exists() or list((tmp_path / "digests").iterdir()) == []


def metadata(images=IMAGES, extra=()) -> str:
    tags = [*extra, *(f"{REGISTRY}/{i}:{t}" for i in images for t in (VERSION, "0.2"))]
    return json.dumps({"tags": tags, "labels": {}})


def a_release(tmp_path: Path, artifacts=None, **per_image) -> tuple[Registry, dict, Path]:
    """Every image's two builds pushed and handed on as artifacts (digests/digests-<arch>-<image>/<hex>), the way
    download-artifact lays them out without merge-multiple. No tag exists yet. per_image[image] is release() keyword
    args."""
    reg = Registry(tmp_path)
    all_builds = {i: reg.release(f"{REGISTRY}/{i}", tag=False, **per_image.get(i.replace("-", "_"), {}))
                  for i in IMAGES}
    root = tmp_path / "digests"
    for image, b in all_builds.items():
        for arch, build in b.items():
            name = f"digests-{arch}-{image}"
            if artifacts is not None and name not in artifacts:
                continue
            (root / name).mkdir(parents=True)
            (root / name / build.digest.removeprefix("sha256:")).touch()
    return reg, all_builds, checkout(tmp_path)


def env_for(**extra) -> dict:
    return {"REGISTRY": REGISTRY, "IMAGES": " ".join(IMAGES), "TAG": f"v{VERSION}", "GITHUB_RUN_ID": "4242",
            "GITHUB_RUN_ATTEMPT": "1", "DOCKER_METADATA_OUTPUT_JSON": metadata(), **extra}


def version_tags_moved(reg: Registry) -> list[str]:
    return [c for c in reg.log("docker") if c.startswith("buildx imagetools create -t")
            and any(f"-t {REGISTRY}/{i}:{t} " in c for i in IMAGES for t in (VERSION, "0.2"))]


def test_the_check_step_reads_every_build_by_digest_and_moves_no_tag(tmp_path):
    reg, all_builds, repo = a_release(tmp_path)
    out = run_step(reg, "manifest", CHECK, repo, **env_for())
    assert out.returncode == 0, out.stderr
    calls = reg.log("docker")
    assert not any(" -t " in c for c in calls) and not any(f":{VERSION}" in c for c in calls)
    for image, b in all_builds.items():
        for build in b.values():
            assert f"buildx imagetools inspect {REGISTRY}/{image}@{build.digest} --raw" in calls
    rows = (tmp_path / "checked").read_text().splitlines()
    assert rows == [f"{i} {all_builds[i]['amd64'].digest} {all_builds[i]['arm64'].digest} "
                    f"{reg.expected(f'{REGISTRY}/{i}')} {REGISTRY}/{i}:{VERSION} {REGISTRY}/{i}:0.2" for i in IMAGES]


@pytest.mark.parametrize("missing", ["digests-arm64-steward-gateway", "digests-amd64-steward"])
def test_the_check_step_refuses_a_release_missing_a_platform_build(tmp_path, missing):
    names = {f"digests-{a}-{i}" for a in ("amd64", "arm64") for i in IMAGES} - {missing}
    reg, _b, repo = a_release(tmp_path, artifacts=names)
    out = run_step(reg, "manifest", CHECK, repo, **env_for())
    assert out.returncode != 0 and missing in out.stderr
    assert reg.log("docker") == []


def test_the_check_step_refuses_an_extra_artifact_or_a_second_digest(tmp_path):
    reg, all_builds, repo = a_release(tmp_path)
    (tmp_path / "digests" / "digests-riscv64-steward").mkdir()
    (tmp_path / "digests" / "digests-riscv64-steward" / ("e" * 64)).touch()
    assert run_step(reg, "manifest", CHECK, repo, **env_for()).returncode != 0
    shutil.rmtree(tmp_path / "digests" / "digests-riscv64-steward")
    (tmp_path / "digests" / "digests-arm64-steward-proxy" / ("e" * 64)).touch()
    out = run_step(reg, "manifest", CHECK, repo, **env_for())
    assert out.returncode != 0 and "digests-arm64-steward-proxy" in out.stderr
    assert reg.log("docker") == []


def test_the_check_step_refuses_both_platforms_handing_on_one_digest(tmp_path):
    reg, all_builds, repo = a_release(tmp_path)
    proxy = tmp_path / "digests" / "digests-arm64-steward-proxy"
    for f in proxy.iterdir():
        f.unlink()
    (proxy / all_builds["steward-proxy"]["amd64"].digest.removeprefix("sha256:")).touch()
    out = run_step(reg, "manifest", CHECK, repo, **env_for())
    assert out.returncode != 0 and "same" in out.stderr


def test_the_check_step_refuses_every_image_when_one_join_is_wrong(tmp_path):
    """An extra platform in the last image's index stops the release before the first image's tag moves."""
    b = builds(f"{REGISTRY}/steward-gateway")
    extra = index_of(b["amd64"].entries + b["arm64"].entries + [image_entry("linux/arm/v7", sha("v7"))])
    reg, _b, repo = a_release(tmp_path, steward_gateway={"dry": extra})
    out = run_step(reg, "manifest", CHECK, repo, **env_for())
    assert out.returncode != 0
    assert not any(" -t " in c for c in reg.log("docker"))
    assert not (tmp_path / "checked").exists()


GATEWAY = f"{REGISTRY}/steward-gateway"


@pytest.mark.parametrize("meta", [
    metadata(["steward", "steward-proxy"]),                                       # the last image has no tags
    json.dumps({"tags": [f"{REGISTRY}/{i}:{t}" for i in IMAGES for t in (VERSION, "0.2")
                         if (i, t) != ("steward-gateway", VERSION)]}),            # nor its version tag
    metadata(extra=[f"{GATEWAY}:-x"]),
    metadata(extra=[f"{GATEWAY}:a/b"]),
    metadata(extra=[f"{GATEWAY}:* -t evil"]),
    metadata(extra=[f"{GATEWAY}:{VERSION} "]),
    metadata(extra=[f"{GATEWAY}:"]),
])
def test_the_check_step_refuses_the_last_images_bad_tags_before_asking_the_registry(tmp_path, meta):
    """Every image's tags are checked in phase 1, so a bad tag for steward-gateway stops the release before steward or
    steward-proxy is tagged or signed."""
    reg, _b, repo = a_release(tmp_path)
    out = run_step(reg, "manifest", CHECK, repo, **env_for(DOCKER_METADATA_OUTPUT_JSON=meta))
    assert out.returncode != 0 and "steward-gateway" in out.stderr and "tag" in out.stderr
    assert reg.log("docker") == [] and not (tmp_path / "checked").exists()


def checked_release(tmp_path: Path, **per_image) -> tuple[Registry, dict, Path]:
    reg, all_builds, repo = a_release(tmp_path, **per_image)
    out = run_step(reg, "manifest", CHECK, repo, **env_for())
    assert out.returncode == 0, out.stderr
    return reg, all_builds, repo


def test_the_sign_step_signs_every_image_by_digest_under_a_run_tag_and_moves_no_version_tag(tmp_path):
    reg, all_builds, repo = checked_release(tmp_path)
    out = run_step(reg, "manifest", SIGN, repo, **env_for())
    assert out.returncode == 0, out.stderr
    calls = reg.log("docker")
    signed = []
    for image, b in all_builds.items():
        ref = f"{REGISTRY}/{image}"
        index = reg.expected(ref)
        create = f"buildx imagetools create -t {ref}:{RUN_TAG} {ref}@{b['amd64'].digest} {ref}@{b['arm64'].digest}"
        read = f"buildx imagetools inspect {ref}:{RUN_TAG} --raw"
        assert calls.count(create) == 1 and calls.count(read) == 1 and calls.index(create) < calls.index(read)
        assert digest_of(reg.get(f"{ref}:{RUN_TAG}")) == index
        signed += [f"{ref}:{VERSION} {index}", f"{ref}:{VERSION} {b['amd64'].image} linux/amd64",
                   f"{ref}:{VERSION} {b['arm64'].image} linux/arm64"]
    assert [c for c in calls if c.startswith("buildx imagetools create -t")] == [
        c for c in calls if c.startswith("buildx imagetools create -t ") and f":{RUN_TAG} " in c]
    assert version_tags_moved(reg) == [] and all(reg.get(f"{REGISTRY}/{i}:{VERSION}") is None for i in IMAGES)
    assert (tmp_path / "release-digests" / "digests").read_text().splitlines() == signed
    assert reg.log("cosign") == [f"sign --yes {line.split()[0].rsplit(':', 1)[0]}@{line.split()[1]}"
                                 for line in signed]


@pytest.mark.parametrize("variant", VARIANTS)
def test_the_sign_step_signs_nothing_of_an_index_repointed_to_other_bytes(tmp_path, variant):
    """A run tag moved to other bytes after create (with this run's entries) stops the release at that image, before
    any version tag moves. Earlier images are signed; the run is re-run."""
    reg, _b, repo = checked_release(tmp_path)
    proxy = f"{REGISTRY}/steward-proxy"
    reg.repoint(f"{proxy}:{RUN_TAG}", raw(same_entries_other_bytes(builds(proxy))[variant]))
    out = run_step(reg, "manifest", SIGN, repo, **env_for())
    assert out.returncode != 0 and reg.expected(proxy) in out.stderr
    assert len(reg.log("cosign")) == 3 and all(f"sign --yes {REGISTRY}/steward@" in c for c in reg.log("cosign"))
    assert version_tags_moved(reg) == []


def test_a_failure_to_sign_moves_no_version_tag(tmp_path):
    """Fulcio or Rekor down: the step fails at the first signature, and no version tag has moved."""
    reg, _b, repo = checked_release(tmp_path)
    (tmp_path / "cosign-fails").touch()
    out = run_step(reg, "manifest", SIGN, repo, **env_for())
    assert out.returncode != 0 and len(reg.log("cosign")) == 1
    assert version_tags_moved(reg) == []


def test_the_move_step_copies_each_signed_index_under_the_version_tags_after_every_signature(tmp_path):
    reg, all_builds, repo = checked_release(tmp_path)
    assert run_step(reg, "manifest", SIGN, repo, **env_for()).returncode == 0
    out = run_step(reg, "manifest", MOVE, repo, **env_for())
    assert out.returncode == 0, out.stderr
    calls = reg.log("docker")
    for image in IMAGES:
        ref = f"{REGISTRY}/{image}"
        index = reg.expected(ref)
        assert calls.count(f"buildx imagetools create -t {ref}:{VERSION} -t {ref}:0.2 {ref}@{index}") == 1
        for t in (VERSION, "0.2"):
            assert digest_of(reg.get(f"{ref}:{t}")) == index                 # the bytes signed
            assert calls.count(f"buildx imagetools inspect {ref}:{t} --raw") == 1
    every = reg.log("all")
    last_signature = max(i for i, line in enumerate(every) if line.startswith("cosign "))
    first_move = min(i for i, line in enumerate(every) if line.startswith("docker buildx imagetools create -t ")
                     and f":{RUN_TAG} " not in line)
    assert last_signature < first_move
    assert len(reg.log("cosign")) == 9


def test_the_move_step_refuses_a_version_tag_read_back_as_other_bytes(tmp_path):
    reg, _b, repo = checked_release(tmp_path)
    assert run_step(reg, "manifest", SIGN, repo, **env_for()).returncode == 0
    reg.repoint(f"{GATEWAY}:0.2", raw(same_entries_other_bytes(builds(GATEWAY))["source_elsewhere"]))
    out = run_step(reg, "manifest", MOVE, repo, **env_for())
    assert out.returncode != 0 and f"{GATEWAY}:0.2" in out.stderr


def test_the_check_step_ignores_a_tag_on_another_repo_and_never_passes_it_on(tmp_path):
    """The metadata names tags for every image; one for another repo is not this image's tag and reaches no row."""
    reg, _b, repo = a_release(tmp_path)
    other = f"{REGISTRY}/elsewhere:{VERSION}"
    out = run_step(reg, "manifest", CHECK, repo, **env_for(DOCKER_METADATA_OUTPUT_JSON=metadata(extra=[other])))
    assert out.returncode == 0, out.stderr
    assert "elsewhere" not in (tmp_path / "checked").read_text()
