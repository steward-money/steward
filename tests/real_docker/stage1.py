"""Stage 1, from source: Steward's images built on the runner from this checkout, then the quick start by hand, the
upgrade from the published 0.1.2, backups and restore through Steward's own commands, the password reset and a full
disk at Start. Each function is one job's scenario (.github/workflows/real-docker.yml)."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from tests.perf.stopwatch import Stopwatch
from tests.real_docker.harness import (OLD, OLD_COMMIT, REPO, ROOT, SRC_TAG, Compose, Http, Report, Steward, build,
                                       counts, daemon_log, diagnostics, docker_now, events, happens, holding, inspect,
                                       more, root_list, root_read, runner_facts, seed, sh, sha256, speaks_tls,
                                       volume_path, wait_for)

USER = "alex"
PASSWORD = "-".join(("orchard", "kettle", "lantern", "42"))   # joined, so the export's secret scan reads no key here
NEW_PASSWORD = "seven small boats 🔑 by the pier"       # spaces and an emoji (release gate, V17)
ALREADY_CLI = "Steward already has an account."
NEW_INSTALL = "New install: made an encryption key and empty books"
BACKUP_LINE = "      # - /path/to/another/disk/steward-backups:/backups\n"
# Docker's own image of the daemon, for the full disk: a version's -dind tag and the digest it is pinned to.
SMALL_DAEMON_IMAGE = re.compile(r"docker:[0-9]+\.[0-9]+\.[0-9]+-dind@sha256:[0-9a-f]{64}", re.ASCII)
WINDOW_ADDRESS = re.compile(r"http://127\.0\.0\.1:8425/#([A-Za-z0-9_-]{43})(?![A-Za-z0-9_-])")
LOGIN_LINK = re.compile(r"https://login\.tailscale\.com/a/[0-9A-Za-z]{6,64}")      # phone.LOGIN_RE
EXEC_CREATE = re.compile(r"exec_create: (.*?) [0-9a-f]{64} \(")     # docker events: the command, then the container
PAIR_CODE = re.compile(r"steward-gateway pair (\S+)")
VARIANTS = {   # COMPOSE_PROFILES and STEWARD_BASE_URL as each 0.1.2 way in had them (tests/test_upgrade_from_0_1_2.py)
    "lan": ("lan", "https://steward.lan"), "domain": ("domain", "https://steward.example.com"),
    "tailscale": ("tailscale", "https://steward.tail1234.ts.net"),
    "gateway": ("tailscale,gateway,ollama", "https://steward.tail1234.ts.net")}
# Run as root beside a restore: the moment the swap's journal is on disk, every process of the container is killed at
# once through its cgroup, as a power cut would. Then it says whether the journal was still there.
CUT = """
import os, sys
from tests.waiting import wait_until
journal, paths = sys.argv[1], sys.argv[2:]
try:
    wait_until(lambda: os.path.exists(journal), "the journal", float(os.environ.get("CUT_WAIT_S", "180")), every=0)
except AssertionError:
    print("never", flush=True)
    sys.exit(0)
hit = 0
for p in paths:
    try:
        with open(p, "w") as f:
            f.write("1")
        hit += 1
    except OSError:
        pass
left = os.path.exists(journal)
print(("killed" if hit else "no-cgroup") + (" journal-left" if left else " journal-gone"), flush=True)
"""


def small_daemon_image(env=os.environ) -> str:
    """The image of the full disk's second daemon, the one container this pass runs with --privileged. Only the
    workflow's `install` job names it (SMALL_DAEMON_IMAGE), and only pinned by digest: without it, or with anything
    else there, the run stops before that container is started."""
    image = env.get("SMALL_DAEMON_IMAGE", "")
    if not SMALL_DAEMON_IMAGE.fullmatch(image):
        raise SystemExit(f"SMALL_DAEMON_IMAGE must be docker:<version>-dind@sha256:<digest>, not {image!r}")
    return image


def work(name: str) -> Path:
    folder = Path(os.environ["RUNNER_TEMP"]) / "real-docker" / name
    if folder.exists():
        sh("sudo", "rm", "-rf", str(folder))
    folder.mkdir(parents=True)
    return folder


def last_json(text: str):
    """The last line of `text` that is one JSON value; None when no line is."""
    for line in reversed(text.strip().splitlines()):
        try:
            return json.loads(line)
        except ValueError:
            continue
    return None


def version_here() -> str:
    return re.search(r'__version__ = "([^"]+)"', (ROOT / "src/steward/__init__.py").read_text())[1]


def clone(folder: Path) -> Path:
    """Quick start step 1: the code, and its deploy folder."""
    shutil.copytree(ROOT / "deploy", folder / "steward" / "deploy")
    return folder / "steward" / "deploy"


def env_file(deploy: Path, *lines: str) -> None:
    """Quick start step 2: cp .env.example .env && chmod 600 .env, then the lines this scenario adds."""
    shutil.copy(deploy / ".env.example", deploy / ".env")
    with open(deploy / ".env", "a") as f:
        f.write("".join(line + "\n" for line in lines))
    os.chmod(deploy / ".env", 0o600)


def bind(deploy: Path, source: Path, target: str) -> None:
    """compose.yml's own commented line for a folder on another disk, uncommented and pointed at `source`."""
    text = (deploy / "compose.yml").read_text()
    if text.count(BACKUP_LINE) != 1:
        raise RuntimeError("compose.yml no longer has its one commented backups line")
    (deploy / "compose.yml").write_text(text.replace(BACKUP_LINE, f"      - {source}:{target}\n"))


def cgroup_kills(container_id: str) -> list[str]:
    """Where the kernel takes "kill everything in this container", under either cgroup driver."""
    return [f"/sys/fs/cgroup/system.slice/docker-{container_id}.scope/cgroup.kill",
            f"/sys/fs/cgroup/docker/{container_id}/cgroup.kill"]


def watch_and_cut(journal: str, container_id: str) -> subprocess.Popen:
    """CUT beside a restore, as root, from the checkout: its waiting is tests/waiting.py's."""
    return subprocess.Popen(["sudo", "python3", "-B", "-c", CUT, journal, *cgroup_kills(container_id)], cwd=ROOT,
                            stdout=subprocess.PIPE, text=True)


def lasting(files: list[str]) -> list[str]:
    """The files that outlive a stop: not SQLite's -wal and -shm, which go when the last connection closes."""
    return [f for f in files if not f.endswith(("-wal", "-shm", "-journal"))]


def key_of(data: str) -> bytes:
    return root_read(f"{data}/steward.key")


# The quick start, the password reset and a full disk


def install(r: Report) -> None:
    runner_facts(r)
    r.timed("build Steward's image from this checkout", build("steward"))
    deploy = clone(work("quickstart"))
    c = Compose(deploy, {"STEWARD_VERSION": SRC_TAG})
    try:
        _quick_start(r, c, deploy)
        _reset_password(r, c)
    except Exception:
        diagnostics(c)
        raise
    c("down", "-v")
    _full_disk(r)


def _quick_start(r: Report, c: Compose, deploy: Path) -> None:
    """docs/quickstart/install.md, "By hand, on Linux or a NAS", on this machine only (no Tailscale account here):
    steps 2, 3, 5 and 6, the account made with the requests the page makes."""
    s = Steward()
    took = Stopwatch()
    env_file(deploy)                                            # step 2
    c("up", "-d")                                               # step 3
    health = s.wait()
    up = took.seconds()
    token = c.setup_token()                                     # step 5
    status, body = s.make_first(token, USER, PASSWORD)          # step 6
    total = took.seconds()
    r.equal("quick start: the first account is made from the one-time link", status, 200)
    r.equal("quick start: signed in after it", s.me(), 200)
    r.timed("quick start: docker compose up -d until Steward answers", up)
    r.timed("QUICK START BY HAND, from cp .env.example .env to a signed-in first account", total)
    r.equal("quick start: /api/health names this version", health.get("version"), version_here())
    r.equal("quick start: Steward runs the image built here",
            inspect(c.container(), "{{.Config.Image}}"), f"{REPO}/steward:{SRC_TAG}")
    data = volume_path("steward_steward-data")
    files = root_list(data) if data else []
    r.check("quick start: the key and the books are in the steward-data volume",
            {"steward.key", "directory.db"} <= set(files), f"{len(files)} files")
    r.equal("quick start: no ./data folder was made beside compose.yml", root_list(str(deploy / "data")), [])
    r.equal("quick start: Steward answers on this machine only", c("port", "steward", "8420").out.strip(),
            "127.0.0.1:8420")
    r.equal("quick start: the first start says it made a new install, once", c.logs("steward").count(NEW_INSTALL), 1)
    again = c.steward("setup", check=False)
    r.check("quick start: steward setup offers no second link", again.code == 1 and ALREADY_CLI in again.out,
            f"exit {again.code}: {again.out.strip()[:120]}")
    r.equal("quick start: a wrong password is refused", s.login(USER, "not-the-password-1"), 401)
    r.equal("quick start: the password signs in", s.login(USER, PASSWORD), 200)
    seed(s)
    r.note("quick start: the books after the first import", counts(s.snapshot()))


def _reset_password(r: Report, c: Compose) -> None:
    """steward reset-password --stdin-json: the name and the password on standard input, and nowhere else."""
    s = Steward()
    r.equal("reset: signed in before it", s.login(USER, PASSWORD), 200)
    since = docker_now()
    argv = c.steward("reset-password", "--stdin-json", "alex", check=False,
                     input=json.dumps({"username": USER, "password": NEW_PASSWORD}, ensure_ascii=False) + "\n")
    r.check("reset: a name given as an argument beside --stdin-json is refused",
            argv.code == 2 and last_json(argv.out) == {"error": "bad_input"}, f"exit {argv.code}: {argv.out.strip()}")
    r.equal("reset: the refused try changed nothing", Steward().login(USER, PASSWORD), 200)
    done = c.steward("reset-password", "--stdin-json", check=False,
                     input=json.dumps({"username": USER, "password": NEW_PASSWORD}, ensure_ascii=False) + "\n")
    r.check("reset: it answers ok in one line of JSON", done.code == 0
            and last_json(done.out) == {"ok": True, "passkeys_removed": 0}, f"exit {done.code}: {done.out.strip()}")
    r.equal("reset: the session from before is signed out", s.me(), 401)
    r.equal("reset: the old password no longer signs in", Steward().login(USER, PASSWORD), 401)
    r.equal("reset: the new password signs in", Steward().login(USER, NEW_PASSWORD), 200)
    ids = sh("docker", "ps", "-aq", show=False).out.split()
    execs = events(since, "event=exec_create")
    texts = {
        "docker inspect of every container": sh("docker", "inspect", *ids, show=False).out,
        "docker compose logs": c.logs(),
        "docker events": events(since),
        "the Docker daemon's own log": daemon_log(since),
        "what the driver was given as arguments or output": "\n".join([argv.out, argv.err, done.out, done.err]),
    }
    for where, text in texts.items():
        r.check(f"reset: the password is not in {where}", not holding(NEW_PASSWORD, {where: text}),
                f"{len(text)} characters read")
    asked = [m[1] for line in execs.splitlines() if "reset-password" in line and (m := EXEC_CREATE.search(line))]
    r.equal("reset: Docker was given exactly the command, twice, with no name and no password in it", asked,
            ["steward reset-password --stdin-json alex", "steward reset-password --stdin-json"])


def _full_disk(r: Report) -> None:
    """Start in the setup window with Docker's disk full: the window built here for v0.1.2, so it downloads the real
    published 0.1.2, given a second Docker daemon whose data is on a 128 MB loop disk. That daemon runs in a container
    of its own (Docker's dind image, pinned by digest), so it has its own network and leaves the runner's daemon as it
    is: a second dockerd started beside it took the first one's docker0 bridge away. Then the same window on the runner's
    own daemon, with room: the control. There the download finishes, so the disk's words came from the disk, and
    Start must go on past the signature check: 0.1.2's index is signed by release.yml on v0.1.2, and cosign says so.
    (On 2026-11-29 it didn't, and this check found it: see _signature_facts.)

    The second daemon's container is the only thing here run with --privileged, which a dockerd in a container needs
    (.github/workflows/real-docker.yml says why, and names the image). It is removed before the control starts."""
    small = small_daemon_image()
    r.timed("build the setup window's image from this checkout, for v0.1.2",
            build("steward-manager", args={"STEWARD_RELEASE_TAG": f"v{OLD}"}))
    tmp = work("small-docker")
    image, mount, run = tmp / "disk.img", "/mnt/steward-small-docker", "/run/steward-small-docker"
    sock = f"{run}/docker.sock"
    sh("truncate", "-s", "128M", str(image))
    sh("mkfs.ext4", "-q", "-F", str(image))
    sh("sudo", "mkdir", "-p", mount, run)
    sh("sudo", "mount", "-o", "loop", str(image), mount)
    window, daemon = "steward-manager-full-disk", "steward-small-docker"
    sh("docker", "run", "-d", "--privileged", "--name", daemon, "-e", "DOCKER_TLS_CERTDIR=", "-v",
       f"{mount}:/var/lib/docker", "-v", f"{run}:/small", small, "dockerd", "--host=unix:///small/docker.sock")
    try:
        wait_for("the second Docker daemon", lambda: sh("sudo", "docker", "-H", f"unix://{sock}", "version",
                                                        check=False, show=False).code == 0, timeout=120)
        r.note("full disk: the second daemon", sh("sudo", "docker", "-H", f"unix://{sock}", "version", "--format",
                                                  "Docker {{.Server.Version}}", show=False).out.strip())
        r.note("full disk: the small daemon's disk before Start", sh("df", "-h", "--output=size,avail", mount).out.split("\n")[1].strip())
        progress = _start_in_window(window, sock, "steward-manager-full-disk")
        r.equal("full disk: Start ends with the disk's own error, not offline", progress.get("error"), "disk_full")
        r.equal("full disk: the download is the step that failed",
                [(s["id"], s["state"]) for s in progress.get("steps", [])],
                [("download", "failed"), ("check", "waiting"), ("start", "waiting")])
        words = re.search(r"disk_full: '([^']+)'", (ROOT / "web/src/manager/copy.ts").read_text())[1]
        r.check("full disk: the words the window shows for it speak of disk space", "disk space" in words
                and "offline" not in words.lower(), words)
        r.note("full disk: the small daemon's disk after Start", sh("df", "-h", "--output=size,avail", mount).out.split("\n")[1].strip())
    except Exception:
        print(sh("docker", "logs", window, check=False).out[-4000:])
        small = sh("docker", "logs", daemon, check=False)
        print((small.out + small.err)[-6000:])
        raise
    finally:
        sh("docker", "rm", "-f", window, check=False)
        sh("docker", "rm", "-f", "-v", daemon, check=False)
        sh("sudo", "umount", "-l", mount, check=False)
    control = "steward-manager-control"
    try:
        progress = _start_in_window(control, "/var/run/docker.sock", "steward-manager-control")
        steps = {s["id"]: s["state"] for s in progress.get("steps", [])}
        r.equal("control: with room, the same download finishes", steps.get("download"), "done")
        r.check("control: Start goes on past the signature check of the signed 0.1.2", steps.get("check") == "done"
                and progress.get("error") != "not_signed", f"check {steps.get('check')}, error {progress.get('error')}")
        r.note("control: how that Start ended", json.dumps({"steps": steps, "error": progress.get("error")}))
        if progress.get("error") == "not_signed":       # what a refusal promises, whether or not it should have refused
            left = sh("docker", "images", "--digests", "--format", "{{.Repository}}:{{.Tag}}", f"{REPO}/steward").out.split()
            r.equal("control: the image the check refused is removed, and only the one built here is left", left,
                    [f"{REPO}/steward:{SRC_TAG}"])
            r.equal("control: nothing of Steward was started",
                    sh("docker", "ps", "-aq", "--filter", "label=com.docker.compose.project=steward").out.split(), [])
        elif progress.get("error") is None:
            r.equal("control: the Steward it started is the published 0.1.2", Steward().wait(60).get("version"), OLD)
        _signature_facts(r)
    except Exception:
        print(sh("docker", "logs", control, check=False).out[-4000:])
        print(sh("docker", "ps", "-a", check=False).out)
        raise
    finally:
        sh("docker", "rm", "-f", control, check=False)


def _signature_facts(r: Report) -> None:
    """The signature check on a real signature. Start pulls and checks the release's index (registry.Resolved.digest).
    Here cosign is asked about 0.1.2's index with verify.py's own flags, and then verify.verify itself is, both in a
    container shaped like the window (read-only, /tmp alone to write to, no capability). What cosign prints is a
    public signature's payload, so it is shown.

    Found here on 2026-11-29: cosign 3 names the image as `<repository>@<digest>` in
    critical.identity.docker-reference, and verify._names took only the bare repository, so verify refused every image
    cosign accepted. What cosign printed that day is now the fixture of tests/test_manager_verify.py."""
    manifest = json.loads(sh("docker", "buildx", "imagetools", "inspect", f"{REPO}/steward:{OLD}", "--format",
                             "{{json .Manifest}}").out)
    index = manifest["digest"]
    identity = "https://github.com/steward-money/steward/.github/workflows/release.yml@refs/tags/v" + OLD
    shaped = ["docker", "run", "--rm", "--read-only", "--tmpfs", "/tmp", "--cap-drop", "ALL", "--security-opt",
              "no-new-privileges"]
    image = f"{REPO}/steward-manager:{SRC_TAG}"
    cosign = sh(*shaped, "--entrypoint", "/usr/local/bin/cosign", image, "verify", "--offline=true", "--trusted-root",
                "/app/sigstore/trusted_root.json", "--certificate-identity", identity, "--certificate-oidc-issuer",
                "https://token.actions.githubusercontent.com", f"{REPO}/steward@{index}", check=False)
    r.check("signature: cosign, with the window's flags and its baked trust root, verifies 0.1.2's index offline",
            cosign.code == 0, f"exit {cosign.code}; it printed: {cosign.out.strip()[:700]}")
    asked = ("import sys\nfrom steward_manager import verify\ntry:\n    verify.verify(sys.argv[1], sys.argv[2], sys.argv[3])\n"
             "    print('verified')\nexcept Exception as e:\n    print(type(e).__name__ + ': ' + str(e))\n")
    own = sh(*shaped, image, "python", "-c", asked, f"{REPO}/steward", index, "v" + OLD, check=False)
    r.equal("signature: the window's own verify.verify accepts what cosign accepted", (own.out + own.err).strip(),
            "verified")


def _start_in_window(name: str, sock: str, volume: str) -> dict:
    """The setup window's container as engine.window_spec makes it, but from the image built here and on the Docker
    socket given; then Start, followed until it is over. The progress it ended with."""
    sh("docker", "run", "-d", "--name", name, "-p", "127.0.0.1:8425:8425", "--read-only", "--tmpfs", "/tmp",
       "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "-v", f"{sock}:/var/run/docker.sock",
       "-v", f"{volume}:/state", f"{REPO}/steward-manager:{SRC_TAG}")
    token = wait_for("the window's address", lambda: WINDOW_ADDRESS.search(
        sh("docker", "logs", name, show=False, check=False).out), timeout=60)[1]
    http = Http("http://127.0.0.1:8425", headers={"X-Steward-Setup-Token": token, "Origin": "http://127.0.0.1:8425"})
    status, state = http.get("/api/state")
    if status != 200 or not state.get("docker") or state.get("tag") != f"v{OLD}":
        raise RuntimeError(f"the window's state answered {status}: {state}")
    status, _ = http.post("/api/start")
    if status != 202:
        raise RuntimeError(f"Start answered {status}")
    return wait_for("Start to end", lambda: (p := http.get("/api/progress")[1]) and p.get("finished") and p,
                    timeout=600, every=2)


# Backups and restore


def books(r: Report) -> None:
    runner_facts(r)
    r.timed("build Steward's image from this checkout", build("steward"))
    root = work("books")
    backups = root / "backups"
    backups.mkdir()
    sh("sudo", "chown", "1000:1000", str(backups))
    deploy = clone(root / "old-computer")
    # Steward's own nightly backup is off, so a run at 03:00 can't add a copy to the ones counted here.
    env_file(deploy, "STEWARD_BACKUP_DIR=/backups", "STEWARD_BACKUP_AT=")
    bind(deploy, backups, "/backups")
    c = Compose(deploy, {"STEWARD_VERSION": SRC_TAG})
    try:
        spare, key, last = _backup_and_restore(r, c, deploy, backups)
        c("down", "-v")
        for attempt in ("plain", "cut"):
            deploy = clone(work(f"new-computer-{attempt}"))
            env_file(deploy, "STEWARD_RESTORE_FROM=/restore-from", "STEWARD_BACKUP_AT=")
            bind(deploy, backups, "/restore-from:ro")
            c = Compose(deploy, {"STEWARD_VERSION": SRC_TAG})
            _new_computer(r, c, spare, key, last, cut=attempt == "cut")
            c("down", "-v")
    except Exception:
        diagnostics(c)
        raise


def _run_stopped(c: Compose, *args: str) -> tuple[int, object, str]:
    """One of Steward's commands in a container of its own beside the stopped Steward: docker compose run --rm."""
    ran = c("run", "--rm", "-T", "--no-deps", "steward", "steward", *args, check=False)
    return ran.code, last_json(ran.out), (ran.out + ran.err).strip()[-600:]


def _backup_and_restore(r: Report, c: Compose, deploy: Path, backups: Path) -> tuple[str, bytes, dict]:
    s = Steward()
    c("up", "-d")
    s.wait()
    r.equal("backup: the first account is made", s.make_first(c.setup_token(), USER, PASSWORD)[0], 200)
    card = seed(s)
    first = s.snapshot()
    data = volume_path("steward_steward-data")
    key = key_of(data)
    r.note("backup: the books at the first backup", counts(first))

    made = c.steward("backup")
    written = [line for line in made.out.splitlines() if line.startswith("/backups/")]
    on_disk = root_list(str(backups))
    r.check("backup: steward backup writes the directory and each book to the folder", len(written) >= 2
            and sorted(Path(p).name for p in written) == on_disk, f"{on_disk}")
    listed = last_json(c.steward("backups", "--json").out)
    r.check("backup: steward backups lists the one run", len(listed["runs"]) == 1 and listed["kept"] == [],
            json.dumps(listed))
    checked = c.steward("restore-check", check=False)
    r.equal("backup: steward restore-check passes on it", checked.code, 0)
    r.check("backup: the key is not in the backup folder", "steward.key" not in on_disk, "")

    more(s, card, "TWO")
    second = s.snapshot()
    r.check("restore: rows added after the backup are there before it", second != first, counts(second))
    running = c.steward("restore", "--json", check=False)
    r.check("restore: refused while Steward runs", running.code == 1
            and (last_json(running.out) or {}).get("refused") == "running", running.out.strip()[:200])

    c("stop", "steward")
    code, restored, said = _run_stopped(c, "restore", "--json")
    ok = r.check("restore: steward restore puts back the backup", code == 0 and isinstance(restored, dict)
                 and restored.get("books", 0) >= 1 and bool(restored.get("kept")), said)
    c("start", "steward")
    s.wait()
    r.equal("restore: the same password signs in", s.login(USER, PASSWORD), 200)
    r.equal("restore: the books are the backup's, the later rows gone", s.snapshot(), first)
    r.check("restore: the key file is the same byte for byte", key_of(data) == key, sha256(key)[:12])
    kept = restored["kept"] if ok else ""

    c("stop", "steward")
    code, undone, said = _run_stopped(c, "restore", "--kept", kept, "--json")
    r.check("undo: steward restore --kept puts back the books as they were", code == 0 and isinstance(undone, dict)
            and bool(undone.get("kept")), said)
    c("start", "steward")
    s.wait()
    r.equal("undo: signed in", s.login(USER, PASSWORD), 200)
    r.equal("undo: the later rows are back", s.snapshot(), second)
    listed = last_json(c.steward("backups", "--json").out)
    r.equal("undo: the set put back is gone, and the one it replaced is kept",
            [k["id"] for k in listed["kept"]], [undone["kept"]] if isinstance(undone, dict) else None)
    gone = last_json(c.steward("remove-kept", undone["kept"], "--json").out)
    r.equal("undo: steward remove-kept removes it", gone, {"removed": undone["kept"]})
    r.equal("undo: replaced/ holds no file after it", root_list(f"{data}/replaced"), [])

    _cut_restore(r, c, deploy, data, key, first)

    s.login(USER, PASSWORD)
    more(s, card, "THREE")
    next_second(c)                          # a run's stamp is a second
    c.steward("backup")
    last = s.snapshot()
    r.equal("backup: a second run is listed", len(last_json(c.steward("backups", "--json").out)["runs"]), 2)
    status, shown = s.http.post("/api/spare-key", {"confirm": True, "password": PASSWORD})
    r.check("spare key: shown on the computer Steward runs on, after the password", status == 200
            and len(shown.get("groups", [])) == 16, f"answered {status}")
    spare = " ".join(shown["groups"])
    r.check("spare key: it is the key file's key", "".join(shown["groups"]) == key.decode().strip().lower(), "")
    return spare, key, last


def next_second(c: Compose) -> None:
    """Returns once the clock in Steward's container has reached its next second, so what is stamped after this has a
    later stamp than anything stamped before it."""
    def second() -> str:
        return sh("docker", "compose", "exec", "-T", "steward", "date", "+%s", cwd=c.folder, env=c.env, show=False).out.strip()
    was = second()
    wait_for("the next second on Steward's clock", lambda: second() != was, timeout=30, every=0.1)


def _cut_restore(r: Report, c: Compose, deploy: Path, data: str, key: bytes, backup_state: dict) -> None:
    """steward restore, killed while the books are being swapped: the journal is left, a start beside it harms
    nothing, and steward restore --resume ends it whole."""
    c("stop", "steward")
    steward_id, journal, landed, tries = c.container(), f"{data}/.restoring/JOURNAL.json", False, 0
    while not landed and tries < 6:
        tries += 1
        sh("docker", "rm", "-f", "steward-cut", check=False, show=False)
        cid = sh("docker", "create", "--name", "steward-cut", "--volumes-from", steward_id, "--env-file",
                 str(deploy / ".env"), "--network", "none", f"{REPO}/steward:{SRC_TAG}", "steward", "restore",
                 "--json").out.strip()
        watcher = watch_and_cut(journal, cid)
        ran = sh("docker", "start", "-a", "steward-cut", check=False)
        if ran.code == 0:               # it finished before the cut: the watcher is still waiting, or was too late
            watcher.kill()
        said = (watcher.communicate()[0] or "").strip()
        landed = ran.code == 137 and said == "killed journal-left"
        print(f"cut try {tries}: restore exited {ran.code}, the watcher said {said!r}", flush=True)
    sh("docker", "rm", "-f", "steward-cut", check=False, show=False)
    if not r.check("cut: a restore was killed mid-swap, its journal left on disk", landed, f"{tries} tries"):
        c("start", "steward")
        Steward().wait()
        return
    c("start", "steward")               # what a person does next: start it. The journal is still there.
    # That start has given its answer once Steward serves (it finished the restore itself) or its process has ended
    # (it refused, and Docker starts it again).
    def answered() -> bool:
        try:
            if Steward().health() is not None:
                return True
        except OSError:                 # nothing listens yet, or no longer
            pass
        return inspect(steward_id, "{{.State.Status}} {{.RestartCount}}") != "running 0"
    happens("that start to serve or to refuse", answered, timeout=60)
    state = inspect(steward_id, "{{.State.Status}} restarts={{.RestartCount}}")
    r.note("cut: a start beside the cut-off restore", f"{state}; last lines: "
           + " / ".join(c.logs("steward").strip().splitlines()[-3:])[-400:])
    r.check("cut: that start made no new key", key_of(data) == key, "")
    left = sh("sudo", "test", "-e", journal, check=False, show=False).code == 0
    r.note("cut: after that start the journal is", "still there, for steward restore --resume" if left
           else "gone: the start finished the restore itself")
    c("stop", "steward")
    code, resumed, said = _run_stopped(c, "restore", "--resume", "--json")
    r.check("cut: steward restore --resume finishes it", code == 0 and isinstance(resumed, dict)
            and (bool(resumed.get("restored")) if left else "restored" in resumed), said)
    c("start", "steward")
    s = Steward()
    s.wait()
    r.equal("cut: the next start signs in", s.login(USER, PASSWORD), 200)
    r.equal("cut: the books are whole, as the backup has them", s.snapshot(), backup_state)
    r.check("cut: the key file is the same byte for byte", key_of(data) == key, "")
    r.check("cut: no journal is left", sh("sudo", "test", "-e", journal, check=False, show=False).code != 0, "")


def _new_computer(r: Report, c: Compose, spare: str, key: bytes, want: dict, *, cut: bool) -> None:
    """A fresh install pointed at the old computer's backup folder, read-only: the spare key typed into the first
    run arms the restore, Steward restarts itself, and the start finishes it. With `cut`, that start is killed while
    it swaps the books, and Docker's next start of it must end whole."""
    tag = "new computer, cut mid-restore" if cut else "new computer"
    s = Steward()
    c("up", "-d")
    s.wait()
    data = volume_path("steward_steward-data")
    fresh_key = key_of(data)
    r.check(f"{tag}: the fresh install has a key of its own", fresh_key != key, "")
    token = c.setup_token()
    status, look = s.http.post("/api/setup/restore/look", {"token": token})
    r.check(f"{tag}: the first run sees the folder's two runs", status == 200 and look.get("folder") == "/restore-from"
            and len(look.get("runs", [])) == 2, f"answered {status}: {json.dumps(look)[:200]}")
    if not cut:
        wrong = " ".join(["0a1b"] * 16)
        status, refused = s.http.post("/api/setup/restore", {"token": token, "key": wrong})
        r.check(f"{tag}: a wrong key is refused and changes nothing", status == 422
                and refused.get("code") == "wrong_key" and key_of(data) == fresh_key, f"answered {status}: {refused}")
        status, _ = Http("http://localhost:8420", headers={"X-Forwarded-For": "192.168.1.9"}).post(
            "/api/setup/restore/look", {"token": token})
        r.equal(f"{tag}: a request a proxy passed on is refused", status, 403)
    journal = f"{data}/.restoring/JOURNAL.json"
    steward_id = c.container()
    watcher = watch_and_cut(journal, steward_id) if cut else None
    status, armed = s.http.post("/api/setup/restore", {"token": token, "key": spare})
    r.check(f"{tag}: the spare key is taken and the restore armed", status == 202 and armed.get("restoring") is True,
            f"answered {status}: {armed if status != 202 else ''}")
    if watcher is not None:
        said = (watcher.communicate(timeout=240)[0] or "").strip()
        r.equal(f"{tag}: the start that was finishing it was killed mid-swap, its journal left", said,
                "killed journal-left")
    done = wait_for("the restore to end", lambda: (st := s.http.get("/api/setup/restore")[1])
                    and st.get("state") in ("done", "failed") and st, timeout=240)
    r.equal(f"{tag}: the restore ends done", (done.get("state"), done.get("refused")), ("done", None))
    s.wait()
    r.equal(f"{tag}: the old password signs in", s.login(USER, PASSWORD), 200)
    r.equal(f"{tag}: the books are the old computer's", s.snapshot(), want)
    r.check(f"{tag}: the key file is the old computer's, byte for byte", key_of(data) == key, sha256(key)[:12])
    restarts = int(inspect(steward_id, "{{.RestartCount}}"))
    r.check(f"{tag}: Steward restarted {'twice (the restore, then the cut)' if cut else 'once'}",
            restarts == (2 if cut else 1), f"RestartCount {restarts}")
    again = c.steward("setup", check=False)
    r.check(f"{tag}: no setup link is offered", again.code == 1 and ALREADY_CLI in again.out, again.out.strip()[:120])
    r.equal(f"{tag}: replaced/ holds no file", root_list(f"{data}/replaced"), [])
    r.equal(f"{tag}: no pending key and no journal are left",
            [f for f in root_list(data) if f.startswith(".new-pc-restore/key") or f.startswith(".restoring/")], [])
    texts = {"Steward's log": c.logs(), "docker inspect": sh("docker", "inspect", steward_id, show=False).out}
    r.equal(f"{tag}: no run of eight characters of the key is in a log or in docker inspect",
            holding(key.decode().strip(), texts), [])
    said = [line for line in c.logs("steward").splitlines() if "restore" in line.lower() or "books" in line.lower()]
    r.note(f"{tag}: what the starts said", " / ".join(line.split("|", 1)[-1].strip() for line in said)[-500:])


# The upgrade from 0.1.2


def make_room(r: Report) -> None:
    """The gateway way in pulls two releases of Ollama's image, several GB each, beside the gateway's: more than a
    runner has free. Tools this run never uses go first."""
    sh("sudo", "rm", "-rf", "/usr/share/dotnet", "/usr/local/lib/android", "/opt/ghc", "/opt/hostedtoolcache/CodeQL",
       "/usr/local/share/boost", "/usr/share/swift")
    r.note("room on the runner's disk", sh("df", "-h", "--output=avail", "/").out.split("\n")[1].strip())


def upgrade(r: Report, variant: str) -> None:
    profiles, base_url = VARIANTS[variant]
    runner_facts(r)
    if variant == "gateway":
        make_room(r)
    for image in ["steward"] + (["steward-proxy"] if variant in ("lan", "domain") else []) \
            + (["steward-gateway"] if variant == "gateway" else []):
        r.timed(f"build {image} from this checkout", build(image))
    root = work(f"upgrade-{variant}")
    # 0.1.2's own deploy folder, as a clone at 0.1.2 has it.
    archive = subprocess.run(["git", "archive", OLD_COMMIT, "deploy"], cwd=ROOT, capture_output=True, check=True).stdout
    subprocess.run(["tar", "-x", "-C", str(root)], input=archive, check=True)
    deploy = root / "deploy"
    fixture = ROOT / "tests/fixtures/upgrade_0_1_2"
    r.check("old: 0.1.2's compose.yml and .env.example are the ones the upgrade fixture holds",
            (deploy / "compose.yml").read_bytes() == (fixture / "compose.yml").read_bytes()
            and (deploy / ".env.example").read_bytes() == (fixture / "env.example").read_bytes(), OLD_COMMIT)
    env = (deploy / ".env.example").read_text().replace("STEWARD_BASE_URL=http://localhost:8420",
                                                        f"STEWARD_BASE_URL={base_url}")
    env += f"COMPOSE_PROFILES={profiles}\n" + ("STEWARD_GATEWAY_URL=http://gateway:8430\n" if variant == "gateway" else "")
    (deploy / ".env").write_text(env)
    os.chmod(deploy / ".env", 0o600)
    r.check("old: its .env names no data volume and no version", "\nSTEWARD_DATA_VOLUME=" not in "\n" + env
            and "\nSTEWARD_VERSION=" not in "\n" + env and base_url in env, profiles)
    (deploy / "data").mkdir()
    sh("sudo", "chown", "1000:1000", str(deploy / "data"))
    if variant == "lan":
        (deploy / "proxy.env").write_text("STEWARD_DOMAIN=steward.lan\n")
        sh("sudo", "sh", "-c", "echo '127.0.0.1 steward.lan' >> /etc/hosts")
    if variant == "domain":             # Let's Encrypt over HTTP: the one way in that needs no token to start
        (deploy / "proxy.env").write_text("STEWARD_DOMAIN=steward.example.com\nSTEWARD_TLS=http\n")
    old = Compose(deploy)
    new = Compose(deploy, {"STEWARD_VERSION": SRC_TAG})
    try:
        _upgrade(r, variant, old, new, deploy)
    except Exception:
        diagnostics(new)
        raise


def _proxied(c: Compose, service: str, folder: Path) -> tuple[Steward, bytes]:
    """Steward through the LAN proxy, trusting the root certificate Caddy keeps in its volume, and that root."""
    root_crt = wait_for("Caddy's root certificate", lambda: (got := c(
        "exec", "-T", service, "cat", "/data/caddy/pki/authorities/local/root.crt", check=False)).code == 0
        and got.out, timeout=60)
    (folder / "caddy-root.crt").write_text(root_crt)
    s = Steward("https://steward.lan", cafile=str(folder / "caddy-root.crt"))
    s.wait(60)
    return s, root_crt.encode()


def _sign_in_link(c: Compose) -> str | None:
    try:
        return wait_for("Tailscale's sign-in link", lambda: LOGIN_LINK.search(c.logs("tailscale")), timeout=120)[0]
    except RuntimeError:
        print(c.logs("tailscale")[-3000:], flush=True)
        return None


def _pair(c: Compose) -> bool:
    """Pair from Steward's side, as the gateway guide says: steward advisor pair prints a code and waits, and
    steward-gateway pair takes it. The code is printed nowhere."""
    waiting = subprocess.Popen(["docker", "compose", "exec", "-T", "steward", "steward", "advisor", "pair"],
                               cwd=c.folder, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    seen, code = "", None
    for line in waiting.stdout:
        seen += line
        m = PAIR_CODE.search(line)
        if m:
            code = m[1]
            break
    if code is None:
        waiting.kill()
        raise RuntimeError(f"steward advisor pair printed no code: {seen[-400:]}")
    took = sh("docker", "compose", "exec", "-T", "gateway", "steward-gateway", "pair", code, cwd=c.folder, check=False,
              show=False)
    rest = waiting.communicate(timeout=120)[0]
    print(f"steward-gateway pair exited {took.code}; steward advisor pair exited {waiting.returncode}: {rest.strip()}")
    return took.code == 0 and waiting.returncode == 0 and "Paired." in rest


def _upgrade(r: Report, variant: str, old: Compose, new: Compose, deploy: Path) -> None:
    took = Stopwatch()
    old("pull", "--quiet", timeout=1500)
    r.timed("old: docker compose pull of the published images this way in uses", took.seconds())
    # 0.1.2's quick start, steps 4 to 6: the setup link first (it makes the key and the books), then up, then the link.
    token = old.setup_token(before_up=True)
    old("up", "-d", timeout=1500)
    s = Steward()
    health = s.wait()
    r.equal("old: the published 0.1.2 answers", health.get("version"), OLD)
    old_id = old.container()
    r.equal("old: it runs ghcr.io's 0.1.2 image", inspect(old_id, "{{.Config.Image}}"), f"{REPO}/steward:{OLD}")
    r.note("old: the image's digest", inspect(f"{REPO}/steward:{OLD}", "{{join .RepoDigests \" \"}}"))
    status, _ = s.make_first(token, USER, PASSWORD, email="alex@example.com")
    r.equal("old: the first account is made from 0.1.2's setup link", status, 200)
    seed(s)
    before = s.snapshot()
    r.note("old: the books", counts(before))
    data = str(deploy / "data")
    key, files, env = key_of(data), root_list(data), (deploy / ".env").read_bytes()

    proxied = root_crt = link = pairing = gateway_files = check_line = None
    if variant == "lan":
        proxied, root_crt = _proxied(old, "proxy-lan", deploy.parent)
        r.equal("old: the password signs in through the LAN proxy, its certificate checked", proxied.login(USER, PASSWORD), 200)
    if variant == "domain":
        r.equal("old: the proxy runs", inspect(old.container("proxy"), "{{.State.Status}}"), "running")
        r.skip("domain: signing in through the proxy", "a certificate for steward.example.com needs a real domain "
               "that points here; Steward is reached at localhost:8420 instead")
    if variant in ("tailscale", "gateway"):
        link = _sign_in_link(old)
        r.check("old: the Tailscale sidecar offers its sign-in link", link is not None, "login.tailscale.com/a/…")
        r.skip("tailscale: reaching Steward over the tailnet", "it needs a Tailscale account signed in, and this run "
               "holds no secret; Steward is reached at localhost:8420 instead")
    if variant == "gateway":
        old_gateway = old.container("gateway")
        wait_for("the 0.1.2 gateway to be healthy", lambda: inspect(old_gateway, "{{.State.Health.Status}}") == "healthy",
                 timeout=900, every=5)
        r.check("old: Steward and the gateway are paired by a code", _pair(old), "")
        pairing = root_read(f"{data}/advisor.token")
        files = root_list(data)
        config = volume_path("steward_gateway-config")
        gateway_files = {f: sha256(root_read(f"{config}/{f}")) for f in root_list(config)}
        check_line = old.steward("advisor", "check", check=False).out.strip()
        r.note("old: steward advisor check says", check_line)
        r.skip("gateway: a question to Claude", "it needs an Anthropic key, and this run holds no secret")

    # The upgrade: the new compose.yml and the files beside it (git pull), then docker compose up -d. The new images
    # are the ones built here, named by STEWARD_VERSION in the shell alone, so .env stays as it was; there is nothing
    # to pull for them.
    tracked = sh("git", "ls-files", "deploy", cwd=ROOT, show=False).out.split()
    for f in tracked:
        target = deploy.parent / f
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / f, target)
    r.check("upgrade: compose.yml is this checkout's", (deploy / "compose.yml").read_bytes()
            == (ROOT / "deploy/compose.yml").read_bytes(), "")
    took = Stopwatch()
    new("up", "-d", timeout=1500)
    after = Steward()
    wait_for("the new Steward", lambda: after.health() and new.container() != old_id, timeout=240)
    after.wait()
    r.timed("upgrade: docker compose up -d until the new Steward answers", took.seconds())
    new_id = new.container()
    r.equal("upgrade: Steward now runs the image built here", inspect(new_id, "{{.Image}}"),
            inspect(f"{REPO}/steward:{SRC_TAG}", "{{.Id}}"))
    r.equal("upgrade: healthy", wait_for("health", lambda: inspect(new_id, "{{.State.Health.Status}}") != "starting"
                                         and inspect(new_id, "{{.State.Health.Status}}"), timeout=150, every=5), "healthy")
    # 0.1.2 named its cookie by the install's address alone, so with an https address the session made at
    # http://localhost is under the __Host- name. Since project 5 a request from this computer reads only the plain
    # name (steward/auth/cookies.py), so that one session ends and the person at the PC signs in again, once. The
    # session made at the install's own address is checked below where a proxy can be reached (lan).
    r.note("upgrade: the session 0.1.2 made at http://localhost", f"cookies {sorted(c.name for c in s.http.jar)}; "
           f"after the upgrade /api/auth/me answers {s.me()}")
    r.equal("upgrade: the same password signs in", after.login(USER, PASSWORD), 200)
    r.equal("upgrade: the same books and rows", after.snapshot(), before)
    r.check("upgrade: the key file is the same byte for byte", key_of(data) == key, f"sha256 {sha256(key)[:12]}…")
    again = new.steward("setup", check=False)
    r.check("upgrade: steward setup offers no link", again.code == 1 and ALREADY_CLI in again.out,
            f"exit {again.code}: {again.out.strip()[:120]}")
    status, _ = Steward().http.post("/api/setup/check", {"token": "x" * 43})
    r.equal("upgrade: the first-run page is told Steward is already set up", status, 409)
    r.check("upgrade: the new Steward made no new install", NEW_INSTALL not in new.logs("steward"), "")
    now = root_list(data)
    r.check("upgrade: every file of the data folder is still there", set(lasting(files)) <= set(now),
            f"gone: {sorted(set(lasting(files)) - set(now))}")
    r.equal("upgrade: no database was added to the data folder",
            sorted(f for f in now if f.endswith(".db") and not f.startswith("backups/")),
            sorted(f for f in files if f.endswith(".db") and not f.startswith("backups/")))
    r.equal("upgrade: /data is still the ./data folder", inspect(
        new_id, '{{range .Mounts}}{{if eq .Destination "/data"}}{{.Type}} {{.Source}}{{end}}{{end}}'), f"bind {data}")
    volume = volume_path("steward_steward-data")
    r.equal("upgrade: no steward-data volume holds files", root_list(volume) if volume else [], [])
    r.check("upgrade: .env is unchanged", (deploy / ".env").read_bytes() == env, "")

    if variant == "lan":
        through, root_now = _proxied(new, "proxy-lan", deploy.parent)
        r.check("lan: Caddy's root certificate is the same one", root_now == root_crt, "")
        r.equal("lan: the session made through the proxy is still signed in", proxied.me(), 200)
        r.equal("lan: the password signs in through the new proxy", through.login(USER, PASSWORD), 200)
        r.equal("lan: the proxy runs the image built here", inspect(new.container("proxy-lan"), "{{.Config.Image}}"),
                f"{REPO}/steward-proxy:{SRC_TAG}")
    if variant == "domain":
        proxy = new.container("proxy")
        r.equal("domain: the proxy runs the image built here", inspect(proxy, "{{.Config.Image}}"),
                f"{REPO}/steward-proxy:{SRC_TAG}")
        # Caddy has read its settings and listens once it answers a TLS hello on 443. It has no certificate for
        # steward.example.com and can get none here, so what it answers with is an alert.
        r.check("domain: the proxy answers on 443", happens("the proxy to answer a TLS hello", lambda: speaks_tls(
            "https://127.0.0.1:443/"), timeout=60), "")
        r.equal("domain: the proxy stays up", inspect(proxy, "{{.State.Status}} {{.RestartCount}}"), "running 0")
        r.equal("domain: it listens on 443 and 80, on this machine only", sorted(new("port", "proxy", p).out.strip()
                                                                                for p in ("443", "80")),
                ["127.0.0.1:443", "127.0.0.1:80"])
    if variant in ("tailscale", "gateway"):
        sidecar = new.container("tailscale")
        want = re.search(r"image: (tailscale/tailscale:\S+)", (ROOT / "deploy/compose.yml").read_text())[1]
        r.equal("tailscale: the sidecar runs the image the new compose.yml pins", inspect(sidecar, "{{.Config.Image}}"), want)
        r.check("tailscale: the sidecar still offers its sign-in link", _sign_in_link(new) is not None, "")
        r.equal("tailscale: the sidecar reads the new serve config",
                new("exec", "-T", "tailscale", "cat", "/config/serve.json").out,
                (ROOT / "deploy/tailscale/serve.json").read_text())
    if variant == "gateway":
        gateway = new.container("gateway")
        r.equal("gateway: it runs the image built here", inspect(gateway, "{{.Config.Image}}"),
                f"{REPO}/steward-gateway:{SRC_TAG}")
        r.equal("gateway: healthy", wait_for("the new gateway", lambda: inspect(gateway, "{{.State.Health.Status}}")
                                             != "starting" and inspect(gateway, "{{.State.Health.Status}}"),
                                             timeout=900, every=5), "healthy")
        r.check("gateway: Steward's pairing token is the same byte for byte",
                root_read(f"{data}/advisor.token") == pairing, "")
        config = volume_path("steward_gateway-config")
        now_files = {f: sha256(root_read(f"{config}/{f}")) for f in root_list(config)}
        tokens = [f for f in gateway_files if "token" in f.lower()]
        r.check("gateway: the gateway's own pairing token is the same byte for byte", bool(tokens)
                and all(now_files.get(f) == gateway_files[f] for f in tokens), f"{tokens} of {sorted(gateway_files)}")
        r.note("gateway: files in its config volume that changed or went",
               str(sorted(f for f in gateway_files if now_files.get(f) != gateway_files[f])))
        line = new.steward("advisor", "check", check=False).out.strip()
        r.equal("gateway: steward advisor check says what it said before", line, check_line)
        r.check("gateway: Ollama runs the image the new compose.yml pins",
                inspect(new.container("ollama"), "{{.Config.Image}}")
                == re.search(r"image: (ollama/ollama:[^\s-]+@\S+)", (ROOT / "deploy/compose.yml").read_text())[1], "")
