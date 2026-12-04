"""The GitHub workflows (release spec 2026-11-05, section 6, PR 11). Every job runs only in the public repo,
steward-money/steward, so a private copy skips them; the two exceptions, each by name and each held to its own limits
below, are pdf-sandbox.yml and real-docker.yml (ANY_COPY). CI is read-only, every action is pinned to a commit, no stored secret is used, and nothing from an event is pasted into a
script."""
import fnmatch
import os
import re
import subprocess
import tomllib
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WF = ROOT / ".github" / "workflows"
WORKFLOWS = ("ci.yml", "release.yml", "arm64-eval.yml", "pdf-sandbox.yml", "real-docker.yml")
REPO = "steward-money/steward"          # the public repo; release.yml names the images after its owner
GUARD = f"github.repository == '{REPO}'"
PINNED = re.compile(r"^\s*(?:- )?uses: [\w.-]+/[\w./-]+@[0-9a-f]{40} # v\d+(?:\.\d+)*$")


def load(name: str) -> dict:
    return yaml.safe_load((WF / name).read_text())


def triggers(wf: dict):
    return wf.get("on", wf.get(True))       # PyYAML reads a bare `on:` key as True


def steps(wf: dict):
    for job in wf["jobs"].values():
        yield from job.get("steps", [])


# The workflows that may run outside the public repo, each by name, each with its reason and its own limits.
# pdf-sandbox.yml: the arm64 PDF sandbox must run on a real arm64 kernel before it merges, this desk is x86_64 and never
# emulates, and every guarded workflow runs only after an export. It is held to: arm64 only, a manual start or a pull
# request that touches the sandbox, 15 minutes a job, no secret, no image, no upload
# (test_the_workflow_that_runs_in_any_copy_can_reach_nothing).
# real-docker.yml: the upgrade from 0.1.2, the restores and the setup window must meet a real Docker daemon before a
# release, the desk runs a live Steward and never runs Docker for a test, and a guarded workflow would first run after
# the export, on the public repo. JR approved it and its minutes on 2026-11-29. It is held to: ubuntu-24.04 (and one
# Windows job that runs no Docker), a manual start or a pull request that touches the deploy files, the Dockerfile, the
# manager, the driver or the workflow, 30 minutes a job, contents: read, no secret, no upload, no push, no login
# (test_the_real_docker_pass_is_held_to_its_limits).
ANY_COPY = frozenset({"pdf-sandbox.yml", "real-docker.yml"})
BUILDS_IMAGES = tuple(name for name in WORKFLOWS if name not in ANY_COPY)


def unguarded(name: str, wf: dict) -> list[str]:
    """The jobs of this workflow that break the rule: outside ANY_COPY, any job without the public-repo guard; inside
    it, any job with a condition at all (a job there runs in every copy, or the exemption says less than it does)."""
    if name in ANY_COPY:
        return [job_id for job_id, job in wf["jobs"].items() if "if" in job]
    return [job_id for job_id, job in wf["jobs"].items() if job.get("if") != GUARD]


@pytest.mark.parametrize("name", WORKFLOWS)
def test_every_job_runs_only_in_the_public_repo(name):
    assert unguarded(name, load(name)) == [], f"{name}: each job needs if: {GUARD}"


def test_every_workflow_file_is_one_this_file_checks():
    """A new workflow that isn't in WORKFLOWS would be checked by nothing, guard included."""
    assert sorted(p.name for p in WF.iterdir()) == sorted(WORKFLOWS)


def test_the_guard_is_still_required_of_every_other_workflow():
    """An exemption is one file's name. The same jobs under any other name, and any guarded workflow with one job's
    guard taken off, still fail."""
    assert ANY_COPY == {"pdf-sandbox.yml", "real-docker.yml"}
    for exempt, others in (("pdf-sandbox.yml", ("ci.yml", "pdf-sandbox-2.yml", "pdf-sandbox.yaml", "sandbox.yml")),
                           ("real-docker.yml", ("ci.yml", "real-docker-2.yml", "real-docker.yaml", "docker.yml"))):
        free = load(exempt)
        assert unguarded(exempt, free) == []
        for other in others:
            assert unguarded(other, free) == list(free["jobs"]), other
    for name in BUILDS_IMAGES:
        wf = load(name)
        first = next(iter(wf["jobs"]))
        del wf["jobs"][first]["if"]
        assert unguarded(name, wf) == [first], name
        wf["jobs"][first]["if"] = "always()"
        assert unguarded(name, wf) == [first], name


def test_the_workflow_that_runs_in_any_copy_can_reach_nothing():
    """pdf-sandbox.yml is the one workflow a private copy runs. It gets no token beyond reading the code, no secret,
    no image build, no upload; only a manual start and a pull request that touches the sandbox trigger it; it runs on
    the arm64 runner alone, 15 minutes a job at most, and runs the trace and the PDF sandbox's tests and nothing else."""
    wf = load("pdf-sandbox.yml")
    text = (WF / "pdf-sandbox.yml").read_text()
    assert wf["permissions"] == {"contents": "read"}
    assert set(triggers(wf)) == {"workflow_dispatch", "pull_request"} and triggers(wf)["workflow_dispatch"] is None
    assert triggers(wf)["pull_request"] == {"paths": ["src/steward_pdf/**", "tests/test_pdf*",
                                                      "tests/test_statement_sandbox.py",
                                                      ".github/workflows/pdf-sandbox.yml"]}
    assert "secrets." not in text and "upload-artifact" not in text and "GITHUB_TOKEN" not in text
    assert not re.search(r"uses: docker/|docker (build|buildx|run|push|pull)|qemu|--platform", text)
    assert set(wf["jobs"]) == {"trace", "tests"}
    for job_id, job in wf["jobs"].items():
        assert job["runs-on"] == "ubuntu-24.04-arm" and job["timeout-minutes"] == 15, job_id
        assert not {"permissions", "strategy", "services", "container", "env"} & set(job), job_id
        assert {s["uses"].split("@")[0] for s in job["steps"] if "uses" in s} == {"actions/checkout",
                                                                                 "astral-sh/setup-uv"}, job_id
    runs = {job_id: [s["run"] for s in job["steps"] if "run" in s] for job_id, job in wf["jobs"].items()}
    ran = {job_id: lines[-1] for job_id, lines in runs.items()}
    assert runs["trace"][-2:] == ["uv run python -m tests.pdf_trace observe", CONFINED_TRACE]
    assert sum("tests.pdf_trace" in line for lines in runs.values() for line in lines) == 2
    words = ran["tests"].split()
    assert words[:3] == ["uv", "run", "pytest"]
    files = [w for w in words[3:] if not w.startswith("-") and w != "no:cacheprovider"]
    assert files and all(fnmatch.fnmatch(f, "tests/test_pdf_*.py") or f in ("tests/test_statement_sandbox.py",
                                                                             "tests/test_conftest_markers.py")
                         for f in files), files
    assert {"tests/test_pdf_tables.py", "tests/test_pdf_syscalls.py", "tests/test_pdf_wall.py",
            "tests/test_statement_sandbox.py"} <= set(files)
    assert all((ROOT / f).is_file() for f in files)


REAL_DOCKER_PATHS = ["deploy/**", "Dockerfile", "src/steward_manager/**", "tests/real_docker/**",
                     ".github/workflows/real-docker.yml"]
# Each job's one scenario of the driver; nothing else of this repository's runs in a job.
REAL_DOCKER_RUNS = {"install": "python3 -m tests.real_docker install", "books": "python3 -m tests.real_docker books",
                    "upgrade": 'python3 -m tests.real_docker upgrade "$VARIANT"',
                    "pasted-line": "uv run --no-sync python -m tests.real_docker pasted-line",
                    "release": 'python3 -m tests.real_docker release "$SCENARIO"'}


SMALL_DAEMON = "docker:29.10.1-dind@sha256:788c403e819858c41171119a6fa32ac79431d3ea5b50596a9712a5a7db5a1679"


def test_the_real_docker_pass_is_held_to_its_limits():
    """real-docker.yml is the other workflow a private copy runs, and it does run Docker. JR's limits of 2026-11-29:
    ubuntu-24.04 runners for every job that touches Docker, and windows-latest only for the one job that runs none; a
    manual start with the two release inputs, or a pull request that touches the five paths; 30 minutes a job; a token
    that reads the code and nothing else; no secret, no upload, no push, no login, no service or container of the
    job's own; only checkout and setup-uv as actions; and each job runs one scenario of the driver."""
    wf = load("real-docker.yml")
    text = (WF / "real-docker.yml").read_text()
    assert wf["permissions"] == {"contents": "read"}
    on = triggers(wf)
    assert set(on) == {"workflow_dispatch", "pull_request"}
    assert on["pull_request"] == {"paths": REAL_DOCKER_PATHS}
    assert set(on["workflow_dispatch"]) == {"inputs"}
    assert set(on["workflow_dispatch"]["inputs"]) == {"release_tag", "next_tag"}
    for name, given in on["workflow_dispatch"]["inputs"].items():
        assert {k: v for k, v in given.items() if k != "description"} == {"required": False, "default": "",
                                                                          "type": "string"}, name
    assert "secrets." not in text and "GITHUB_TOKEN" not in text and "upload-artifact" not in text
    assert not re.search(r"docker (push|login)|uses: docker/|cosign sign|gh (release|pr|api) ", text)
    assert set(wf["jobs"]) == set(REAL_DOCKER_RUNS)
    for job_id, job in wf["jobs"].items():
        assert job["timeout-minutes"] == 30, job_id
        assert job["runs-on"] == ("windows-latest" if job_id == "pasted-line" else "ubuntu-24.04"), job_id
        assert not {"permissions", "services", "container", "env", "if", "environment"} & set(job), job_id
        assert {s["uses"].split("@")[0] for s in job["steps"] if "uses" in s} <= {"actions/checkout",
                                                                                  "astral-sh/setup-uv"}, job_id
        assert not any("if" in s or "continue-on-error" in s for s in job["steps"]), job_id
        runs = [s["run"] for s in job["steps"] if "run" in s]
        assert runs[-1] == REAL_DOCKER_RUNS[job_id], job_id
        assert runs[:-1] == (["uv sync --frozen --no-dev --only-group manager --no-install-project"]
                             if job_id == "pasted-line" else []), job_id
    # What a matrix or an input fills in reaches the driver through the step's environment only, and the driver
    # checks it (tests/test_real_docker_driver.py); the matrices are fixed lists.
    assert wf["jobs"]["upgrade"]["strategy"]["matrix"] == {"variant": ["lan", "domain", "tailscale", "gateway"]}
    assert wf["jobs"]["release"]["strategy"]["matrix"] == {"scenario": ["window", "flows", "adopt"]}
    envs = {job_id: s.get("env") for job_id, job in wf["jobs"].items() for s in job["steps"]
            if "tests.real_docker" in s.get("run", "")}
    assert envs == {"install": {"SMALL_DAEMON_IMAGE": SMALL_DAEMON}, "books": None, "pasted-line": None,
                    "upgrade": {"VARIANT": "${{ matrix.variant }}"},
                    "release": {"SCENARIO": "${{ matrix.scenario }}", "RELEASE_TAG": "${{ inputs.release_tag }}",
                                "NEXT_TAG": "${{ inputs.next_tag }}"}}
    # One container runs with --privileged: the full disk's second Docker daemon, in the install job. Its image is
    # Docker's own, pinned by digest, and named in that job's step and nowhere else; the driver takes no other
    # (tests/test_real_docker_driver.py) and has the flag in one call, in stage1._full_disk.
    assert re.fullmatch(r"docker:[0-9]+\.[0-9]+\.[0-9]+-dind@sha256:[0-9a-f]{64}", SMALL_DAEMON)
    assert text.count("SMALL_DAEMON_IMAGE") == 1 and text.count(SMALL_DAEMON) == 1
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    assert not re.search(r"docker:[^\s@]*dind(?!@sha256:)", code) and "privileged" not in code
    driver = {p.name: p.read_text() for p in (ROOT / "tests/real_docker").glob("*.py")}
    assert {name: source.count('"--privileged"') for name, source in driver.items() if "privileged" in source} == {
        "stage1.py": 1}
    full_disk = driver["stage1.py"].split("def _full_disk(", 1)[1].split("\ndef ", 1)[0]
    assert '"--privileged"' in full_disk and "small = small_daemon_image()" in full_disk
    assert '"docker:' not in driver["stage1.py"].replace('re.compile(r"docker:', "")
    # The Windows job runs no Docker: its scenario never runs the docker program, only the stand-in it builds and
    # puts first on PATH for the three shells.
    windows = (ROOT / "tests/real_docker/windows.py").read_text()
    assert '"docker",' not in windows and "docker compose" not in windows and " sh(" not in windows
    assert "from tests.real_docker.harness import Report\n" in windows


@pytest.mark.parametrize("name", WORKFLOWS)
def test_every_action_is_pinned_to_a_commit_with_its_version(name):
    lines = [line for line in (WF / name).read_text().splitlines() if "uses:" in line]
    assert lines and [line for line in lines if not PINNED.match(line)] == []


@pytest.mark.parametrize("name", WORKFLOWS)
def test_no_stored_secret_and_nothing_untrusted_in_a_script(name):
    text = (WF / name).read_text()
    assert set(re.findall(r"secrets\.(\w+)", text)) <= {"GITHUB_TOKEN"}
    assert "pull_request_target" not in text and "workflow_run" not in text
    for step in steps(load(name)):
        assert "${{" not in step.get("run", ""), step.get("name") or step.get("run")


@pytest.mark.parametrize("name", WORKFLOWS)
def test_checkout_never_keeps_the_token(name):
    checkouts = [s for s in steps(load(name)) if s.get("uses", "").startswith("actions/checkout@")]
    assert checkouts and all(s["with"]["persist-credentials"] is False for s in checkouts)


@pytest.mark.parametrize("name", BUILDS_IMAGES)
def test_every_buildx_setup_names_an_exact_version(name):
    found = [s for s in steps(load(name)) if s.get("uses", "").startswith("docker/setup-buildx-action@")]
    assert found
    for s in found:
        assert re.fullmatch(r"v\d+\.\d+\.\d+", str(s.get("with", {}).get("version", ""))), s


CONFINED_TRACE = "uv run python -m tests.pdf_trace confined --check tests/fixtures/pdf_observed_$(uname -m).txt"


def test_a_skipped_sandbox_fails_the_arm64_run():
    """A green arm64 job in which the real child never ran is the failure project 7 most needs to exclude: in
    pdf-sandbox.yml a confined_child test that would skip stops the run instead. The variable is the pytest step's
    own, so nothing else in the job sees it. (ci.yml's pytest step doesn't set it yet.)"""
    suites = [s for s in load("pdf-sandbox.yml")["jobs"]["tests"]["steps"] if "pytest" in s.get("run", "")]
    assert len(suites) == 1 and suites[0].get("env") == {"STEWARD_REQUIRE_SANDBOX": "1"}
    assert (WF / "pdf-sandbox.yml").read_text().count("STEWARD_REQUIRE_SANDBOX") == 1


def test_the_confined_trace_is_checked_against_this_processors_own_list():
    """Review Focus 4: a Python or glibc update that makes the confined reader ask for a call its list doesn't hold, or
    meet a refusal, fails the arm64 job by name, before any PDF fails as unreadable on someone's machine."""
    steps = load("pdf-sandbox.yml")["jobs"]["trace"]["steps"]
    assert [s["run"] for s in steps if "run" in s][-1] == CONFINED_TRACE
    assert (ROOT / "tests/fixtures/pdf_observed_aarch64.txt").is_file()
    assert (ROOT / "tests/fixtures/pdf_observed_x86_64.txt").is_file()


def test_ci_runs_on_main_and_pull_requests_read_only():
    wf = load("ci.yml")
    assert triggers(wf) == {"push": {"branches": ["main"]}, "pull_request": None}
    assert wf["permissions"] == {"contents": "read"}
    assert all("permissions" not in job for job in wf["jobs"].values())


def test_ci_runs_every_suite_the_claims_and_the_secret_scan():
    runs = "\n".join(s.get("run", "") for s in steps(load("ci.yml")))
    for cmd in ("uv sync --frozen", "uv run pytest tests/test_claims.py -q", "uv run pytest -n auto -q", "npm ci",
                "npx vitest run", "npx tsc --noEmit", "npm run build",
                "go install github.com/zricethezav/gitleaks/v8@v8.30.1", "gitleaks git --config ",
                "--ignore-gitleaks-allow", "--gitleaks-ignore-path", "--redact"):
        assert cmd in runs, cmd


def test_ci_builds_every_image_without_pushing():
    job = load("ci.yml")["jobs"]["images"]
    rows = job["strategy"]["matrix"]["include"]
    want = {("steward", ".", "Dockerfile"), ("proxy", "deploy/proxy", "deploy/proxy/Dockerfile"),
            ("gateway", ".", "deploy/gateway/Dockerfile"), ("manager", ".", "deploy/manager/Dockerfile")}
    assert {(r["name"], r["context"], r["file"], r["platform"], r["runner"]) for r in rows} == (
        {(*w, "linux/amd64", "ubuntu-24.04") for w in want} | {(*w, "linux/arm64", "ubuntu-24.04-arm") for w in want})
    assert len(rows) == 8 and job["runs-on"] == "${{ matrix.runner }}"
    build = next(s for s in job["steps"] if s.get("uses", "").startswith("docker/build-push-action@"))
    assert build["with"]["push"] is False and build["with"]["platforms"] == "${{ matrix.platform }}"
    assert build["with"]["load"] is True
    # A CI build has no release tag, so the manager it builds can't download anything.
    assert "build-args" not in build["with"] and all(set(r) == {"name", "context", "file", "platform", "runner"}
                                                     for r in rows)


def test_ci_runs_each_image_on_its_own_platform():
    steps = load("ci.yml")["jobs"]["images"]["steps"]
    check = next(s for s in steps if s.get("name") == "Check the image on its own platform")
    assert "< scripts/image_check.py" in check["run"] and "/fixture:ro" in check["run"]


def test_ci_runs_the_python_suite_on_both_arches():
    job = load("ci.yml")["jobs"]["python"]
    assert job["strategy"]["matrix"]["runner"] == ["ubuntu-24.04", "ubuntu-24.04-arm"]
    assert job["runs-on"] == "${{ matrix.runner }}"
    apt = next(s for s in job["steps"] if "libssl-dev" in s.get("run", ""))
    assert apt["if"] == "runner.arch == 'ARM64'"


def test_ci_checks_the_gpu_dockerfiles_without_building_them():
    job = load("ci.yml")["jobs"]["gpu-dockerfiles"]
    runs = [s.get("run", "").strip() for s in job["steps"]]
    assert runs[-2:] == ["docker buildx build --check -f deploy/gateway/Dockerfile.cuda .",
                         "docker buildx build --check -f deploy/gateway/Dockerfile.rocm ."]
    assert any(s.get("uses", "").startswith("docker/setup-buildx-action@") for s in job["steps"])


def test_the_secret_scan_reads_the_whole_history_with_the_root_config():
    job = load("ci.yml")["jobs"]["gitleaks"]
    checkout = next(s for s in job["steps"] if s.get("uses", "").startswith("actions/checkout@"))
    assert checkout["with"]["fetch-depth"] == 0
    assert (ROOT / ".gitleaks.toml").is_file()
    # gitleaks skips every file whose path equals --config's: a copy outside the checkout keeps .gitleaks.toml's own
    # history scanned (`--config .gitleaks.toml` left it unread in every commit).
    scan = next(s["run"] for s in job["steps"] if "gitleaks git" in s.get("run", ""))
    assert 'cp .gitleaks.toml "$RUNNER_TEMP/gitleaks.toml"' in scan
    assert 'gitleaks git --config "$RUNNER_TEMP/gitleaks.toml" ' in scan and scan.rstrip().endswith(" .")
    assert scan.index("cp .gitleaks.toml") < scan.index("gitleaks git")


def test_the_web_job_scans_the_built_bundle_with_the_same_pinned_gitleaks():
    """The 0.1.2 image scan flagged the web bundle (a fact's name minified right after `key:`) on release day. The web
    job runs the export's gitleaks over web/dist after the build, so a pull request fails first."""
    jobs = load("ci.yml")["jobs"]
    web = jobs["web"]
    runs = [s.get("run", "") for s in web["steps"]]
    install = next(r for r in runs if r.startswith("go install github.com/zricethezav/gitleaks/"))
    assert install in [s.get("run", "") for s in jobs["gitleaks"]["steps"]]          # the same pinned version
    assert any(s.get("uses", "").startswith("actions/setup-go@") for s in web["steps"])
    scan = next(r for r in runs if "gitleaks dir" in r)
    assert runs.index(scan) > runs.index("npm run build") and runs.index(scan) > runs.index(install)
    assert "gitleaks dir dist --config ../.gitleaks.toml" in scan
    assert web["defaults"]["run"]["working-directory"] == "web" and (ROOT / "web" / "../.gitleaks.toml").is_file()
    for flag in ("--ignore-gitleaks-allow", '--gitleaks-ignore-path "$RUNNER_TEMP/none.gitleaksignore"', "--redact",
                 "--exit-code 1"):
        assert flag in scan, flag
    assert ': > "$RUNNER_TEMP/none.gitleaksignore"' in scan


def test_release_runs_on_version_tags_only_with_no_default_permissions():
    wf = load("release.yml")
    assert triggers(wf) == {"push": {"tags": ["v*"]}}
    assert wf["permissions"] == {}


def test_one_release_runs_at_a_time_across_every_tag():
    """Two releases (v0.2.0 and v0.2.1) both move the 0.2 tag; a group per ref would let them race for it."""
    assert load("release.yml")["concurrency"] == {"group": "release", "cancel-in-progress": False}


IMAGES = ["steward", "steward-proxy", "steward-gateway", "steward-manager"]
NAME_THE_IMAGE = 'echo "IMAGE=ghcr.io/${GITHUB_REPOSITORY_OWNER,,}/${NAME}" >> "$GITHUB_ENV"'   # ghcr.io/steward-money/<image>
SEMVER_TAGS = "type=semver,pattern={{version}}\ntype=semver,pattern={{major}}.{{minor}}\n"


def by_action(job: dict) -> dict:
    return {s["uses"].split("@")[0]: s for s in job["steps"] if "uses" in s}


NAME_THE_IMAGES = 'echo "REGISTRY=ghcr.io/${GITHUB_REPOSITORY_OWNER,,}" >> "$GITHUB_ENV"'
CHECK = "Check every image's platform digests before any tag moves"
SIGN = "Sign every image's index and platforms by digest, keyless, before any version tag moves"
MOVE = "Move the version tags to the signed indexes"


def test_release_signs_each_image_keyless_with_an_sbom_and_provenance():
    jobs = load("release.yml")["jobs"]
    image, manifest = jobs["image"], jobs["manifest"]
    assert image["permissions"] == {"contents": "read", "packages": "write"}           # pushes by digest, signs nothing
    assert manifest["permissions"] == {"contents": "read", "packages": "write", "id-token": "write"}
    assert {(r["image"], r["context"], r["file"]) for r in image["strategy"]["matrix"]["include"]} == {
        ("steward", ".", "Dockerfile"), ("steward-proxy", "deploy/proxy", "deploy/proxy/Dockerfile"),
        ("steward-gateway", ".", "deploy/gateway/Dockerfile"), ("steward-manager", ".", "deploy/manager/Dockerfile")}
    # One manifest job for every image, so no image's tag moves until all of them have checked.
    assert "strategy" not in manifest
    name = next(s for s in image["steps"] if s.get("name") == "Name the image")
    assert name["run"] == NAME_THE_IMAGE and name["env"] == {"NAME": "${{ matrix.image }}"}
    names = next(s for s in manifest["steps"] if s.get("name") == "Name the images")
    assert names["run"] == NAME_THE_IMAGES and "env" not in names
    for job in (image, manifest):
        by = by_action(job)
        assert {"docker/setup-buildx-action", "docker/metadata-action"} <= set(by)
        assert by["docker/login-action"]["with"] == {"registry": "ghcr.io", "username": "${{ github.actor }}",
                                                     "password": "${{ secrets.GITHUB_TOKEN }}"}
    assert by_action(image)["docker/metadata-action"]["with"] == {"images": "${{ env.IMAGE }}",
                                                                  "flavor": "latest=false", "tags": SEMVER_TAGS}
    assert by_action(manifest)["docker/metadata-action"]["with"] == {
        "images": "".join(f"${{{{ env.REGISTRY }}}}/{i}\n" for i in IMAGES), "flavor": "latest=false",
        "tags": SEMVER_TAGS}
    assert "sigstore/cosign-installer" in by_action(manifest) and "sigstore/cosign-installer" not in by_action(image)
    build = by_action(image)["docker/build-push-action"]
    assert build["id"] == "build"
    assert {k: build["with"][k] for k in ("platforms", "sbom", "provenance")} == {
        "platforms": "${{ matrix.platform }}", "sbom": True, "provenance": "mode=max"}
    assert build["with"]["outputs"] == (
        "type=image,name=${{ env.IMAGE }},push-by-digest=true,name-canonical=true,push=true")
    assert build["with"]["labels"] == "${{ steps.meta.outputs.labels }}"
    assert "tags" not in build["with"] and "push" not in build["with"]             # only manifest writes tags
    step_names = [s.get("name") for s in manifest["steps"]]
    sign = next(s for s in manifest["steps"] if "cosign sign" in s.get("run", ""))
    assert sign["name"] == SIGN
    assert step_names.index(SIGN) == step_names.index(CHECK) + 1 and step_names.index(MOVE) == step_names.index(SIGN) + 1
    assert sign["env"] == {"TAG": "${{ github.ref_name }}"}
    assert "set -euo pipefail" in sign["run"]
    # Signed under a tag for this run alone, read back by its bytes against the index digest the check took.
    assert 'run_ref="${repo}:run-${GITHUB_RUN_ID}-${GITHUB_RUN_ATTEMPT}"' in sign["run"]
    assert ('scripts/image_digests.sh verify "$run_ref" "$amd64" "$arm64" "$index" < /dev/null > "$RUNNER_TEMP/signed"'
            in sign["run"])
    assert 'cosign sign --yes "${ref%:*}@${digest}" < /dev/null' in sign["run"]   # by digest, never by tag
    assert 'done < "$RUNNER_TEMP/signed"' in sign["run"]
    assert sum("cosign sign" in s.get("run", "") for job in jobs.values() for s in job["steps"]) == 1
    text = (WF / "release.yml").read_text()
    assert "cuda" not in text and "rocm" not in text                               # Steward never publishes vendor software


def test_release_builds_each_platform_on_its_own_runner():
    job = load("release.yml")["jobs"]["image"]
    rows = job["strategy"]["matrix"]["include"]
    assert {(r["image"], r["platform"], r["runner"]) for r in rows} == {
        (i, p, r) for i in IMAGES
        for p, r in (("linux/amd64", "ubuntu-24.04"), ("linux/arm64", "ubuntu-24.04-arm"))}
    assert len(rows) == 2 * len(IMAGES) and all(r["arch"] == r["platform"].removeprefix("linux/") for r in rows)
    assert job["runs-on"] == "${{ matrix.runner }}" and job["strategy"]["fail-fast"] is True


def test_each_platform_hands_its_digest_to_the_join():
    jobs = load("release.yml")["jobs"]
    export = next(s for s in jobs["image"]["steps"] if s.get("name") == "Export the digest")
    assert export["env"] == {"DIGEST": "${{ steps.build.outputs.digest }}"}
    assert "set -euo pipefail" in export["run"]
    assert '[[ "$DIGEST" =~ ^sha256:[0-9a-f]{64}$ ]]' in export["run"]
    assert 'touch "$RUNNER_TEMP/digests/${DIGEST#sha256:}"' in export["run"]
    assert by_action(jobs["image"])["actions/upload-artifact"]["with"] == {
        "name": "digests-${{ matrix.arch }}-${{ matrix.image }}", "path": "${{ runner.temp }}/digests/*",
        "if-no-files-found": "error", "retention-days": 1}
    # Each artifact in its own folder (no merge-multiple), so two platforms with one digest can't merge into one file.
    assert by_action(jobs["manifest"])["actions/download-artifact"]["with"] == {
        "path": "${{ runner.temp }}/digests", "pattern": "digests-*"}


def test_the_manifest_job_downloads_exactly_the_eight_platform_digests():
    """The download pattern matches against every artifact the run uploaded (minimatch, like fnmatch here since no
    name has a `/`), and the check step refuses any folder but the eight it expects, named from IMAGES."""
    jobs = load("release.yml")["jobs"]
    def fill(template: str, row: dict) -> str:
        return re.sub(r"\$\{\{ matrix\.(\w+) \}\}", lambda m: row[m.group(1)], template)
    upload = by_action(jobs["image"])["actions/upload-artifact"]["with"]["name"]
    pattern = by_action(jobs["manifest"])["actions/download-artifact"]["with"]["pattern"]
    rows = jobs["image"]["strategy"]["matrix"]["include"]
    names = [fill(upload, r) for r in rows]
    assert len(set(names)) == 2 * len(IMAGES) == 8 and all(fnmatch.fnmatchcase(n, pattern) for n in names)
    assert not fnmatch.fnmatchcase("signed-digests", pattern)
    check = next(s for s in jobs["manifest"]["steps"] if s.get("name") == CHECK)
    assert check["env"]["IMAGES"].split() == IMAGES
    assert 'want+=("digests-${arch}-${image}")' in check["run"]


def test_no_tag_moves_before_every_image_checks():
    """Review Focus 3: every image's platform digests are read by digest, their joined index checked (a dry run) and
    their tags checked before the first `imagetools create -t`; every image is signed by digest under a run tag before
    a version tag moves; and a version tag is only ever a copy of a signed index, by digest, confirmed by its bytes."""
    jobs = load("release.yml")["jobs"]
    steps_ = jobs["manifest"]["steps"]
    step_names = [s.get("name") for s in steps_]
    check = steps_[step_names.index(CHECK)]
    assert all("imagetools create" not in s.get("run", "") for s in steps_[:step_names.index(CHECK)])
    assert "imagetools create" not in check["run"] and "cosign" not in check["run"]
    assert ('index="$(scripts/image_digests.sh check "${REGISTRY}/${image}" "$amd64" "$arm64" < /dev/null)"'
            in check["run"])
    assert 'mapfile -t tags < <(' in check["run"]                      # every image's tags, before any registry read
    assert check["run"].index("mapfile -t tags") < check["run"].index("image_digests.sh check")
    assert 'rows[i]="$image $amd64 $arm64 $index $tags"' in check["run"]
    tagging = [s for job in jobs.values() for s in job["steps"] if "imagetools create" in s.get("run", "")]
    assert [s["name"] for s in tagging] == [SIGN, MOVE]
    sign, move = (s["run"] for s in tagging)
    assert 'docker buildx imagetools create -t "$run_ref" "${repo}@${amd64}" "${repo}@${arm64}" < /dev/null' in sign
    assert sign.count("imagetools create") == 1
    assert sign.index("imagetools create") < sign.index("image_digests.sh verify") < sign.index("cosign sign")
    assert "cosign" not in move
    assert 'docker buildx imagetools create "${args[@]}" "${repo}@${index}" < /dev/null' in move
    assert move.count("imagetools create") == 1
    assert move.index("imagetools create") < move.index('scripts/image_digests.sh confirm "$t" "$index" < /dev/null')
    for run in (sign, move):
        assert 'mapfile -t rows < "$RUNNER_TEMP/checked"' in run       # the digests and tags the check step passed
    # No command substitution is left to word-splitting: each one is quoted or is the right side of an assignment.
    for line in (check["run"] + sign + move).splitlines():
        assert not re.search(r"(?<![\"=])\$\(", line), line
    # Each tag is read back once in the whole workflow, by verify or confirm; nothing else asks the registry about one.
    runs = "\n".join(s.get("run", "") for job in jobs.values() for s in job["steps"])
    assert runs.count("image_digests.sh verify") == 1 and runs.count("image_digests.sh confirm") == 1
    assert "imagetools inspect" not in runs


def test_release_joins_exactly_two_digests_per_image():
    check = next(s for s in load("release.yml")["jobs"]["manifest"]["steps"] if s.get("name") == CHECK)
    run = check["run"]
    assert 'mapfile -t files < <(ls -A "$RUNNER_TEMP/digests/digests-${arch}-${image}")' in run
    assert '[ "${#files[@]}" -ne 1 ]' in run
    assert "^[0-9a-f]{64}$" in run


def test_no_context_value_reaches_a_shell_except_through_env():
    """github.*, steps.*, matrix.*, env.*, needs.*, inputs.* and secrets.* all arrive as environment variables; a
    `${{ }}` inside run: would paste its value into the script before bash parses it."""
    for name in WORKFLOWS:
        text = (WF / name).read_text()
        for step in steps(load(name)):
            run = step.get("run", "")
            assert not re.search(r"\$\{\{\s*(github|steps|matrix|env|needs|inputs|secrets|vars|runner)\b", run), (
                name, step.get("name"))
        # The same, read from the text, so a run: block YAML would parse differently can't slip past.
        for _indent, block in re.findall(r"^( *)(?:- )?run: \|\n((?:\1 .*\n|[ \t]*\n)+)", text, re.M):
            assert "${{" not in block, name


def test_no_image_is_built_for_a_version_without_release_notes():
    jobs = load("release.yml")["jobs"]
    assert list(jobs) == ["notes", "image", "manifest", "release"]
    notes = jobs["notes"]
    assert notes["permissions"] == {"contents": "read"}
    assert "needs" not in notes
    assert [s["run"] for s in notes["steps"] if "run" in s] == ['python3 scripts/release_notes.py check "$TAG"']
    assert notes["steps"][-1]["env"] == {"TAG": "${{ github.ref_name }}"}
    assert jobs["image"]["needs"] == "notes"
    assert jobs["manifest"]["needs"] == "image"


def test_the_release_job_publishes_the_notes_and_digests_with_contents_write_only():
    """The notes list exactly the digests the manifest job signed, handed on as an artifact, not a second read of the
    tags."""
    jobs = load("release.yml")["jobs"]
    job = jobs["release"]
    assert job["needs"] == "manifest"
    assert job["permissions"] == {"contents": "write"}
    upload = by_action(jobs["manifest"])["actions/upload-artifact"]["with"]
    assert upload == {"name": "signed-digests", "path": "${{ runner.temp }}/release-digests/digests",
                      "if-no-files-found": "error", "retention-days": 1}
    assert by_action(job)["actions/download-artifact"]["with"] == {
        "name": "signed-digests", "path": "${{ runner.temp }}/release-digests"}
    by_name = {s.get("name"): s for s in job["steps"]}
    write = by_name["Write the notes with the image digests"]
    check = next(s for s in jobs["manifest"]["steps"] if s.get("name") == CHECK)
    assert write["env"]["IMAGES"].split() == check["env"]["IMAGES"].split() == IMAGES   # every image released
    assert {r["image"] for r in jobs["image"]["strategy"]["matrix"]["include"]} == set(IMAGES)
    assert 'ref="ghcr.io/${GITHUB_REPOSITORY_OWNER,,}/${name}:${TAG#v}"' in write["run"]
    assert """[ "$(awk -v p="$ref" '$1 == p' "$list" | wc -l)" -eq 3 ]""" in write["run"]
    assert 'python3 scripts/release_notes.py body "$TAG" < "$list"' in write["run"]
    assert "set -euo pipefail" in write["run"]
    assert any(s.get("uses", "").startswith("actions/checkout@") for s in job["steps"])   # the script comes from it
    publish = by_name["Publish the GitHub Release"]
    assert publish["env"]["GH_TOKEN"] == "${{ secrets.GITHUB_TOKEN }}"    # by env, never in the script
    run = publish["run"]
    create = next(line.strip() for line in run.splitlines() if "gh release create" in line)
    assert create == ('gh release create "$TAG" --title "$title" --notes-file "$RUNNER_TEMP/notes.md" --verify-tag '
                      '"${prerelease[@]}"')
    assert 'title="Steward ${TAG#v}"' in run
    assert ('gh release edit "$TAG" --title "$title" --notes-file "$RUNNER_TEMP/notes.md" "${prerelease[@]}"'
            in run)   # a re-run updates


def test_only_the_manager_is_built_with_the_release_tag():
    """The manager bakes in the tag it verifies Steward's signature against; no other image takes a build argument."""
    image = load("release.yml")["jobs"]["image"]
    rows = image["strategy"]["matrix"]["include"]
    tagged = [r for r in rows if "build_args" in r]
    assert [(r["image"], r["arch"]) for r in tagged] == [("steward-manager", "amd64"), ("steward-manager", "arm64")]
    assert all(r["build_args"] == "STEWARD_RELEASE_TAG=${{ github.ref_name }}" for r in tagged)
    assert by_action(image)["docker/build-push-action"]["with"]["build-args"] == "${{ matrix.build_args }}"
    assert re.search(r"^ARG STEWARD_RELEASE_TAG=$", (ROOT / "deploy/manager/Dockerfile").read_text(), re.M)


def test_release_pins_the_cosign_the_manager_bundles():
    """The manager verifies with the cosign release that signs: one version, so a signature format change can't split
    them."""
    want = re.search(r"cosign/cosign:(v3[\d.]+)@", (ROOT / "deploy/manager/Dockerfile").read_text()).group(1)
    assert by_action(load("release.yml")["jobs"]["manifest"])["sigstore/cosign-installer"]["with"]["cosign-release"] == want


PRERELEASE = """prerelease=()
if [[ "$TAG" == *-* ]]; then
  prerelease=(--prerelease)
fi
"""


def test_a_release_candidate_is_published_as_a_prerelease():
    """v0.2.0-rc.1 holds a '-' and is a prerelease, so GitHub never shows it as the latest release; v0.2.0 is not."""
    publish = next(s for s in load("release.yml")["jobs"]["release"]["steps"]
                   if s.get("name") == "Publish the GitHub Release")
    run = publish["run"]
    assert PRERELEASE in run and run.index(PRERELEASE) < run.index("gh release")
    script = PRERELEASE + 'printf "%s\\n" "${#prerelease[@]}" "${prerelease[@]}"'
    for tag, want in (("v0.2.0-rc.1", ["1", "--prerelease"]), ("v0.2.0", ["0"]), ("v1.0.0-beta", ["1", "--prerelease"])):
        out = subprocess.run(["bash", "-euo", "pipefail", "-c", script], env={"TAG": tag}, capture_output=True,
                             text=True, check=True).stdout.split()
        assert out == want, tag


PLACEHOLDER = "ORG-" + "PLACEHOLDER"    # the org's stand-in before the repo had a name; split so this file passes
SKIP = {"node_modules", "dist", "__pycache__", "test-results", "playwright-report"}


def test_the_org_placeholder_is_gone_everywhere():
    """The repo's name is real now, so nothing may still say the placeholder: no step replaces it any more. Historical
    plans and specs (docs/superpowers, never exported) keep it."""
    hits = []
    for folder, dirs, files in os.walk(ROOT):
        here = Path(folder)
        dirs[:] = [d for d in dirs if d not in SKIP and (d == ".github" or not d.startswith("."))
                   and (here / d) != ROOT / "docs" / "superpowers"]
        for name in files:
            try:
                text = (here / name).read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            if PLACEHOLDER in text:
                hits.append((here / name).relative_to(ROOT).as_posix())
    assert hits == []


def test_the_arm64_eval_runs_the_models_eval_inside_the_arm64_gateway_image():
    wf = load("arm64-eval.yml")
    assert triggers(wf) == {"workflow_dispatch": None, "push": {"tags": ["v*"]}} and wf["permissions"] == {"contents": "read"}
    job = wf["jobs"]["redaction"]
    assert job["runs-on"] == "ubuntu-24.04-arm"
    build = next(s for s in job["steps"] if s.get("uses", "").startswith("docker/build-push-action@"))
    assert {k: build["with"][k] for k in ("file", "platforms", "push", "load")} == {
        "file": "deploy/gateway/Dockerfile", "platforms": "linux/arm64", "push": False, "load": True}
    run = next(s for s in job["steps"] if s.get("name") == "Redaction eval on arm64")
    assert "-m models tests/gateway/test_models_eval.py" in run["run"] and "steward-gateway eval redaction" in run["run"]
    locked = {p["name"]: p["version"] for p in tomllib.loads((ROOT / "uv.lock").read_text())["package"]}
    assert run["env"] == {"PYTEST": locked["pytest"], "PYTEST_TIMEOUT": locked["pytest-timeout"]}
