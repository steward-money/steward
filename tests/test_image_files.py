"""The app image (release spec 2026-11-05, section 6): its three bases pinned by digest, its own non-root user, and
nothing secret baked in. A digest bump changes them here; this checks their shape."""
import re
import subprocess
from pathlib import Path

import pytest

from tests.dockerfile_run import run_step, trace

ROOT = Path(__file__).resolve().parents[1]
DIGEST = r"@sha256:[0-9a-f]{64}"


def dockerfile() -> str:
    return (ROOT / "Dockerfile").read_text()


def test_app_bases_are_pinned_by_digest():
    froms = re.findall(r"^FROM (\S+) AS (\w+)$", dockerfile(), re.M)
    assert [(re.sub(DIGEST + "$", "", ref), stage) for ref, stage in froms] == [
        ("node:26-alpine", "web"), ("python:3.12-slim", "base")]
    assert all(re.search(DIGEST + "$", ref) for ref, _ in froms)


def test_uv_comes_from_a_pinned_image():
    external = [r for r in re.findall(r"^COPY --from=(\S+) ", dockerfile(), re.M) if r != "web"]
    assert len(external) == 1 and re.fullmatch(re.escape("ghcr.io/astral-sh/uv:0.9") + DIGEST, external[0])


def test_app_runs_as_its_own_non_root_user():
    d = dockerfile()
    assert "RUN useradd -u 1000 -m steward" in d
    assert re.findall(r"^USER (\S+)$", d, re.M) == ["steward"]
    assert d.index("USER steward") < d.index('CMD ["steward", "serve"]')


def test_the_image_bakes_in_no_secret():
    d = dockerfile()
    assert not re.search(r"^ARG ", d, re.M)
    env = {}
    for line in d.splitlines():
        if line.startswith("ENV "):
            env.update(re.findall(r'(\w+)=("[^"]*"|\S+)', line[4:]))
    assert set(env) == {"STEWARD_DATA_DIR", "STEWARD_HOST", "STEWARD_PORT", "PATH"}
    ignored = (ROOT / ".dockerignore").read_text().splitlines()
    for pattern in ("data", "*.key", ".env*", "**/.playwright-mcp"):
        assert pattern in ignored, pattern


DOCKERFILES = sorted(p for p in ROOT.rglob("Dockerfile*")
                     if not {"node_modules", ".venv", ".claude"} & set(p.relative_to(ROOT).parts))
UV_CACHE_MOUNT = re.compile(r"--mount=type=cache,(?:\S*,)?target=/root/\.cache/uv\b")


def runs(text: str) -> list[str]:
    """A Dockerfile's RUN instructions, each with its continuation lines joined and its comments dropped."""
    joined = re.sub(r"\\\n(?:[ \t]*#[^\n]*\n)*", " ", "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#")))
    return [line[4:] for line in joined.splitlines() if line.startswith("RUN ")]


def uv_commands(run: str) -> list[str]:
    """Each uv command in a RUN, from uv to the next &&, ||, ;, | or end."""
    return [c.strip() for c in re.split(r"&&|\|\||;|\|", run) if re.match(r"\s*!?\s*(?:\S*/)?uv\s", c)]


def test_the_dockerfiles_are_found():
    assert {p.relative_to(ROOT).as_posix() for p in DOCKERFILES} == {
        "Dockerfile", "deploy/gateway/Dockerfile", "deploy/gateway/Dockerfile.cuda", "deploy/gateway/Dockerfile.rocm",
        "deploy/manager/Dockerfile", "deploy/proxy/Dockerfile"}


def test_no_image_keeps_uvs_download_cache():
    """uv's cache (/root/.cache/uv) left in a layer is megabytes of wheels nobody runs. Each uv command passes --no-cache,
    or its RUN mounts a BuildKit cache at that folder or removes the folder before the layer ends."""
    using = set()
    for path in DOCKERFILES:
        for run in runs(path.read_text()):
            commands = uv_commands(run)
            if not commands:
                continue
            using.add(path.relative_to(ROOT).as_posix())
            if UV_CACHE_MOUNT.search(run) or re.search(r"&& rm -rf /root/\.cache/uv\s*$", run):
                continue
            for c in commands:
                assert re.search(r"\s--no-cache(\s|$)", c), f"{path.relative_to(ROOT)}: {c[:80]}"
    assert using == {"Dockerfile", "deploy/gateway/Dockerfile", "deploy/gateway/Dockerfile.cuda",
                     "deploy/gateway/Dockerfile.rocm", "deploy/manager/Dockerfile"}


def test_the_uv_cache_check_catches_a_command_without_no_cache():
    run = runs("RUN uv sync --frozen --no-cache \\\n && uv pip list --python x | grep -q y\n")[0]
    assert [bool(re.search(r"\s--no-cache(\s|$)", c)) for c in uv_commands(run)] == [True, False]
    assert UV_CACHE_MOUNT.search("--mount=type=cache,target=/root/.cache/uv uv sync")
    assert uv_commands("python -c 'import uv' && echo uv") == []


def test_playwright_mcp_output_is_never_tracked():
    assert ".playwright-mcp/" in (ROOT / ".gitignore").read_text().splitlines()


def test_ci_builds_the_web_app_on_the_same_node_major_as_the_image():
    """The Dockerfile's web stage and CI's setup-node are two pins of one thing; a bump to one must move the other."""
    image = re.search(r"^FROM node:(\d+)-alpine", (ROOT / "Dockerfile").read_text(), re.M)
    ci = re.findall(r'node-version:\s*"?(\d+)', (ROOT / ".github/workflows/ci.yml").read_text())
    assert image and ci, "the Dockerfile's node stage or CI's setup-node moved"
    assert set(ci) == {image.group(1)}, f"CI uses Node {sorted(set(ci))}, the image Node {image.group(1)}"


SYNC = "uv sync --frozen --no-dev --no-cache"


def test_on_amd64_the_app_image_installs_exactly_as_before(tmp_path):
    calls = trace(run_step(ROOT / "Dockerfile", SYNC), "x86_64", tmp_path)
    assert [c for c in calls if c[0] != "uname"] == [
        ["uv", *SYNC.split()[1:]], [".venv/bin/python", "-c", "import sqlcipher3.dbapi2"]]


def test_on_arm64_the_build_tools_come_and_go_in_the_same_step(tmp_path):
    calls = [c for c in trace(run_step(ROOT / "Dockerfile", SYNC), "aarch64", tmp_path) if c[0] != "uname"]
    assert [c[0] for c in calls] == ["apt-get", "apt-get", "uv", "strip", "apt-get", "rm", ".venv/bin/python"]
    assert calls[1][-3:] == ["gcc=4:14.2.0-1", "libc6-dev=2.41-12+deb13u6", "libssl-dev=3.5.10-1~deb13u1"]
    assert calls[4][:4] == ["apt-get", "purge", "-y", "--auto-remove"] and set(calls[4][4:]) == {"gcc", "libc6-dev", "libssl-dev"}


def test_the_gateway_pins_the_same_arm64_build_tools_as_the_app():
    """Both images build sqlcipher3 from its sdist on arm64 with one set of pinned build tools. A Debian security update
    moves a pin (libssl-dev 3.5.9 to 3.5.10 on Dec 4, 2026); moving it in one Dockerfile must move it in the other."""
    def pins(path: str) -> list[str]:
        return re.findall(r"apt-get install -y --no-install-recommends ([^;]+);", (ROOT / path).read_text())
    app = pins("Dockerfile")
    assert len(app) == 1 and pins("deploy/gateway/Dockerfile") == app


def test_a_failed_arm64_install_stops_the_build(tmp_path):
    with pytest.raises(subprocess.CalledProcessError):
        trace(run_step(ROOT / "Dockerfile", SYNC), "aarch64", tmp_path, env={"FAIL_APT": "1"})


# The manager's image (simple install 3a): Steward's own bases, so a friend downloads those layers once; cosign and
# docker-compose copied from their publishers' images by digest; only the manager's package and dependency group.
def manager_dockerfile() -> str:
    return (ROOT / "deploy/manager/Dockerfile").read_text()


def digest_of(text: str, base: str) -> str:
    """The whole pinned reference that starts with `base` ("node:26-alpine@sha256:..."), checked to end in a digest."""
    found = set(re.findall(re.escape(base) + r"\S*", text))
    assert len(found) == 1, (base, found)
    (ref,) = found
    assert re.search(DIGEST + "$", ref), ref
    return ref


def env_of(text: str) -> dict[str, str]:
    """The ENV the final image keeps: its last stage's (an earlier stage's ENV stays in that stage)."""
    env = {}
    for line in re.split(r"^FROM .*$", text, flags=re.M)[-1].splitlines():
        if line.startswith("ENV "):
            env.update((k, v.strip('"')) for k, v in re.findall(r'(\w+)=("[^"]*"|\S+)', line[4:]))
    return env


def test_the_manager_shares_stewards_bases_and_pins_every_image_by_digest():
    m, s = manager_dockerfile(), dockerfile()
    for base in ("node:26-alpine@", "python:3.12-slim@", "ghcr.io/astral-sh/uv:"):
        assert digest_of(m, base) == digest_of(s, base)
    assert re.search(r"cosign/cosign:v3[\d.]+" + DIGEST, m) and re.search(r"docker/compose-bin:v2[\d.]+" + DIGEST, m)
    froms = re.findall(r"^FROM (\S+)(?: AS (\w+))?$", m, re.M)
    assert [(re.sub(r"[:@].*", "", ref), stage) for ref, stage in froms] == [
        ("node", "web"), ("ghcr.io/sigstore/cosign/cosign", "cosign"), ("cosign", "trust"),
        ("docker/compose-bin", "compose"), ("python", "")]
    stages = {"web", "cosign", "trust", "compose"}
    refs = [ref for ref, _ in froms] + re.findall(r"^COPY --from=(\S+) ", m, re.M)
    assert [ref for ref in refs if ref not in stages and not re.search(DIGEST + "$", ref)] == []


def test_the_manager_installs_only_its_own_group_and_copies_only_its_package():
    from steward_manager import compose, project, server, verify
    m = manager_dockerfile()
    assert [c for r in runs(m) for c in uv_commands(r)] == [
        "uv sync --frozen --no-dev --only-group manager --no-install-project --no-cache"]
    assert re.findall(r"^COPY (?!--from=)(.+)$", m, re.M) == [
        "web/package.json web/package-lock.json ./", "web/ ./",
        "pyproject.toml uv.lock README.md ./", "src/steward_manager ./steward_manager",
        "deploy/compose.yml ./project/compose.yml", "deploy/tailscale/serve.json ./project/tailscale/serve.json"]
    builds = [r for r in runs(m) if "npm run" in r]
    assert builds == ["npm run build:manager"]
    # Where the Dockerfile puts each piece is where the manager's code looks for it.
    assert re.findall(r"^WORKDIR (\S+)$", m, re.M)[-1] == "/app" and env_of(m)["PYTHONPATH"] == "/app"
    assert project.SHIPPED == Path("/app/project") and server.DIST == Path("/app/web/dist-manager")
    copied = {dest for dest in re.findall(r"^COPY --from=\S+ \S+ (\S+)$", m, re.M)}
    assert copied == {"/usr/local/bin/uv", "./web/dist-manager", compose.COMPOSE, verify.COSIGN, str(verify.TRUSTED_ROOT)}


def test_the_manager_listens_widely_only_inside_its_container_and_has_no_release_tag_by_default():
    from steward_manager import release, server
    m = manager_dockerfile()
    env = env_of(m)
    assert env["STEWARD_MANAGER_LISTEN"] == "0.0.0.0" and env["STEWARD_RELEASE_TAG"] == "$STEWARD_RELEASE_TAG"
    assert 'os.environ.get("STEWARD_MANAGER_LISTEN", "127.0.0.1")' in (ROOT / "src/steward_manager/server.py").read_text()
    assert re.findall(r"^ARG (\S+)$", m, re.M) == ["STEWARD_RELEASE_TAG="]
    assert release.release_tag({"STEWARD_RELEASE_TAG": ""}) is None     # a build with no tag starts nothing
    assert re.findall(r"^EXPOSE (\d+)$", m, re.M) == [str(server.PORT)]
    assert re.findall(r"^VOLUME (.+)$", m, re.M) == ['["/state"]']
    assert m.rstrip().endswith('CMD ["python", "-m", "steward_manager"]')
    # Root inside its own container (plan decision 5), with the reason written where a USER line would be.
    assert not re.search(r"^USER ", m, re.M)
    comments = " ".join(line.lstrip("# ") for line in m.splitlines() if line.startswith("#"))
    assert "No USER line" in comments and "Holding the socket is already control of Docker" in comments


def test_the_manager_bakes_in_no_secret():
    assert set(env_of(manager_dockerfile())) == {"STEWARD_RELEASE_TAG", "STEWARD_MANAGER_LISTEN", "HOME", "PYTHONPATH",
                                                 "PATH"}
    ignored = (ROOT / ".dockerignore").read_text().splitlines()
    for pattern in ("data", "*.key", ".env*", "**/.env*", "**/*.token", "web/dist-manager"):
        assert pattern in ignored, pattern
