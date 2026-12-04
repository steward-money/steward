"""Stage 2, the release mode: the manager's own flows against a release's signed images on ghcr.io, started as a
friend starts them, by the pasted line. It runs only when the workflow is started by hand with `release_tag` (and
`next_tag` for the update); with no tag every scenario says so and ends green.

NOT YET RUN: no release holds a steward-manager image until rc.1 is cut, so nothing below has met a real daemon. The
first run with a tag is this file's own test; expect to correct it there."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

from tests.perf.stopwatch import Stopwatch
from tests.real_docker.harness import (OLD, OLD_COMMIT, REPO, ROOT, Compose, Http, Report, Steward, daemon_log,
                                       docker_now, events, happens, holding, inspect, root_list, root_read,
                                       runner_facts, seed, sh, sha256, volume_path, wait_for)
from tests.real_docker.stage1 import PASSWORD, USER, WINDOW_ADDRESS, key_of, work

TAG = re.compile(r"v\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)?", re.ASCII)
MANAGER = f"{REPO}/steward-manager"
# The window's link is marked as opened by the manager: /setup?from=manager#<token>, with &restore=1 on a restore
SETUP_LINK = re.compile(r"/setup(?:\?from=manager(?:&restore=1)?)?#(\S+)")
WINDOW = "steward-manager"
WINDOW_LABEL = "app.stewardmoney.window"
IDENTITY = "https://github.com/steward-money/steward/.github/workflows/release.yml@refs/tags/"
ISSUER = "https://token.actions.githubusercontent.com"
IMAGES = ("steward", "steward-proxy", "steward-gateway", "steward-manager")
IDLE_S = 15 * 60                    # server.IDLE_S: the window closes itself after this long with nothing going
HANDED_S = 120                      # window.HANDED_S: how long a window that handed over goes on answering
LOGIN_URL = re.compile(r"https://login\.tailscale\.com/a/[0-9A-Za-z]{6,64}")        # phone.LOGIN_RE
FAKE_KEY = "sk-ant-pq7Zx3KfW9mT4vLb2NcR8yHd5GjA6sUe1XoV0iQw"       # made up; its shape is all that is real


def tags(env=os.environ) -> tuple[str | None, str | None]:
    """The release to run against and the one to update to, from the workflow's inputs. None for one left empty;
    anything that isn't a release tag stops the run before Docker is asked a thing."""
    out = []
    for name in ("RELEASE_TAG", "NEXT_TAG"):
        value = env.get(name, "").strip()
        if value and not TAG.fullmatch(value):
            sys.exit(f"{name} isn't a release tag like v0.2.0-rc.1")
        out.append(value or None)
    if out[1] and not out[0]:
        sys.exit("NEXT_TAG needs RELEASE_TAG")
    return out[0], out[1]


def index_digest(image: str, tag: str) -> str:
    """The signed index digest of a release's image on ghcr.io, which the pasted line is pinned to."""
    got = json.loads(sh("docker", "buildx", "imagetools", "inspect", f"{REPO}/{image}:{tag[1:]}", "--format",
                        "{{json .Manifest}}").out)
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", got.get("digest", "")):
        raise RuntimeError(f"{image}:{tag[1:]} has no digest on ghcr.io")
    return got["digest"]


def the_line(tag: str, digest: str) -> str:
    sys.path.insert(0, str(ROOT / "src"))
    from steward_manager import pasted
    return pasted.line("bash", tag[1:], digest)


def paste(line: str) -> tuple[int, str, str | None]:
    """Paste the line into bash. The launcher's exit code, what it printed, and the token in the address it gave."""
    ran = sh("bash", "-c", line, check=False, show=False)
    m = WINDOW_ADDRESS.search(ran.out)
    print(f"the pasted line exited {ran.code}:\n{WINDOW_ADDRESS.sub('http://127.0.0.1:8425/#…', ran.out)}{ran.err}")
    return ran.code, ran.out, m and m[1]


def window(token: str) -> Http:
    return Http("http://127.0.0.1:8425", headers={"X-Steward-Setup-Token": token, "Origin": "http://127.0.0.1:8425"})


def windows_here() -> list[dict]:
    """Every container made from the manager's image or carrying the window's label: name, id, state, image, label."""
    rows = [json.loads(line) for line in sh("docker", "ps", "-a", "--no-trunc", "--format", "{{json .}}",
                                            show=False).out.splitlines()]
    return [{"name": row["Names"], "id": row["ID"], "state": row["State"], "image": row["Image"]}
            for row in rows if MANAGER in row["Image"] or WINDOW_LABEL in row.get("Labels", "")]


def start_steward(r: Report, http: Http, tag: str) -> Steward:
    """Start in the window, followed to its end, then the first account from the link the window gives."""
    r.equal("Start is taken", http.post("/api/start")[0], 202)
    progress = wait_for("Start to end", lambda: (p := http.get("/api/progress")[1]) and p.get("finished") and p,
                        timeout=900, every=2)
    r.equal("Start: Downloaded, Checked, Started, with no error",
            ([(s["id"], s["state"]) for s in progress["steps"]], progress["error"]),
            ([("download", "done"), ("check", "done"), ("start", "done")], None))
    r.note("Start: what it says of the backup folder", json.dumps(progress.get("backups")))
    s = Steward()
    r.equal("Start: Steward answers as this release", s.wait(120).get("version"), tag[1:])
    status, link = http.post("/api/setup-link")
    token = re.search(SETUP_LINK, (link or {}).get("link", "") if isinstance(link, dict) else "")
    r.check("Start: the window gives the one-time link", status == 200 and token is not None, f"answered {status}")
    r.equal("Start: the first account is made from it", s.make_first(token[1], USER, PASSWORD)[0] if token else None, 200)
    return s


def release(r: Report, scenario: str) -> None:
    tag, next_tag = tags()
    if tag is None:
        r.skip(f"stage 2, {scenario}", "no release_tag was given: this runs from workflow_dispatch once rc.1 is cut")
        return
    runner_facts(r)
    {"window": _window, "flows": _flows, "adopt": _adopt}[scenario](r, tag, next_tag)


# The line pasted twice, the kept window, Start, the idle exit and the reopening


def _signed(r: Report, tag: str, manager: str) -> None:
    """cosign, as the manager's own image carries it, checks each of the release's images against release.yml's
    identity on this tag."""
    for image in IMAGES:
        ran = sh("docker", "run", "--rm", "--entrypoint", "cosign", manager, "verify", "--certificate-identity",
                 IDENTITY + tag, "--certificate-oidc-issuer", ISSUER, f"{REPO}/{image}:{tag[1:]}", check=False)
        r.check(f"signed: {image} is signed by release.yml on {tag}", ran.code == 0, ran.err.strip()[-200:])


def _window(r: Report, tag: str, next_tag: str | None) -> None:
    digest = index_digest("steward-manager", tag)
    line = the_line(tag, digest)
    r.note("the line", line)
    _signed(r, tag, f"{MANAGER}@{digest}")

    code, said, first = paste(line)
    r.check("first paste: it exits 0 and prints the address", code == 0 and first is not None
            and "Steward's setup is running." in said, f"exit {code}")
    here = windows_here()
    r.equal("first paste: one container is left, the window, running, from the pinned image",
            [(w["name"], w["state"], w["image"]) for w in here], [(WINDOW, "running", f"{MANAGER}@{digest}")])
    first_id = here[0]["id"] if here else ""
    spec = json.loads(sh("docker", "inspect", WINDOW, show=False).out)[0]
    host = spec["HostConfig"]
    r.equal("kept window: it is kept when it stops, and nothing restarts it",
            (host["AutoRemove"], host["RestartPolicy"]["Name"]), (False, "no"))
    r.equal("kept window: read-only, no capability, no new privileges, port 8425 on this computer only",
            (host["ReadonlyRootfs"], host["CapDrop"], host["SecurityOpt"], host["PortBindings"]),
            (True, ["ALL"], ["no-new-privileges"], {"8425/tcp": [{"HostIp": "127.0.0.1", "HostPort": "8425"}]}))
    r.equal("kept window: Docker's socket and its own volume, nothing else",
            sorted(host["Binds"]), ["/var/run/docker.sock:/var/run/docker.sock", "steward-manager:/state"])
    r.equal("kept window: labelled with its release", spec["Config"]["Labels"].get(WINDOW_LABEL), tag)
    r.equal("kept window: the Documents folder is the one bash filled in",
            [e for e in spec["Config"]["Env"] if e.startswith("STEWARD_HOST_DOCUMENTS=")],
            [f"STEWARD_HOST_DOCUMENTS={os.environ['HOME']}/Documents"])

    code, said, second = paste(line)
    r.check("second paste, the first still running: it exits 0 with a new address", code == 0 and second is not None
            and second != first, f"exit {code}")
    here = windows_here()
    r.check("second paste: one window is left under the name, a new one", [(w["name"], w["state"]) for w in here]
            == [(WINDOW, "running")] and here[0]["id"] != first_id, json.dumps(here))
    r.equal("second paste: the first window's code no longer opens it", window(first).get("/api/state")[0], 401)
    http = window(second)
    status, state = http.get("/api/state")
    r.check("second paste: the new code opens it", status == 200 and state.get("tag") == tag and state.get("docker"),
            f"answered {status}")

    status, page = Http("http://localhost:8425").get("/")
    r.check("localhost:8425 without the code: the page opens", status == 200 and isinstance(page, str)
            and "<html" in page.lower(), f"answered {status}")
    r.equal("localhost:8425 without the code: no route of the window answers", Http("http://localhost:8425").get("/api/state")[0], 401)
    asset = re.search(r'src="(/assets/[^"]+\.js)"', page if isinstance(page, str) else "")
    steps = re.search(r"REOPEN_STEPS = \[(.*?)\]", (ROOT / "web/src/manager/copy.ts").read_text(), re.S)
    words = re.findall(r"'([^']+)'", steps[1]) if steps else []
    script = Http("http://localhost:8425").get(asset[1])[1] if asset else ""
    r.check("localhost:8425 without the code: the page carries the three steps to open the window again",
            len(words) == 3 and all(w in script for w in words), f"{words}")

    s = start_steward(r, http, tag)
    idle = Stopwatch()                          # the last request with the code
    r.note("idle exit: waiting with nothing going", f"{IDLE_S // 60} minutes, then up to 150 s more")
    wait_for("the window to close itself", lambda: inspect(WINDOW, "{{.State.Status}}") == "exited",
             timeout=IDLE_S + 150, every=5)
    closed_after = idle.seconds()
    r.check("idle exit: still running half a minute before the 15 minutes are up", closed_after >= IDLE_S - 30,
            f"it closed after {closed_after:.0f} s")
    r.timed("idle exit: the window closed itself after", closed_after)
    r.equal("idle exit: it exited 0 and is still there to be started", inspect(WINDOW, "{{.State.ExitCode}}"), "0")
    r.check("idle exit: Steward keeps running", s.health() is not None, "")

    since = docker_now()
    sh("docker", "start", WINDOW)
    third = wait_for("the reopened window's address", lambda: WINDOW_ADDRESS.search(
        sh("docker", "logs", "--since", since, WINDOW, show=False, check=False).out), timeout=60)[1]
    r.check("docker start: its Logs give a new address", third not in (first, second), "")
    status, state = window(third).get("/api/state")
    r.check("docker start: that address opens the window on its own running Steward", status == 200
            and state["existing"]["own"] is True and state["running"] is True, f"answered {status}")


# Phone access to Tailscale's sign-in link, Ask with a stand-in for Anthropic, and the update


def _service(name: str) -> str | None:
    got = sh("docker", "ps", "-a", "-q", "--no-trunc", "--filter", f"label=com.docker.compose.service={name}",
             show=False).out.split()
    return got[0] if len(got) == 1 else None


def _phone(r: Report, http: Http) -> None:
    r.equal("phone: Turn on is taken", http.post("/api/phone/on")[0], 202)
    seen = wait_for("Tailscale's sign-in link", lambda: (p := http.get("/api/phone")[1])
                    and (LOGIN_URL.fullmatch(p.get("login_url") or "") or p.get("error")) and p, timeout=420, every=3)
    r.check("phone: the window shows Tailscale's sign-in link", seen.get("phase") == "sign_in"
            and LOGIN_URL.fullmatch(seen.get("login_url") or "") is not None, f"{seen.get('phase')} {seen.get('error')}")
    sidecar = _service("tailscale")
    r.check("phone: the sidecar runs", sidecar is not None and inspect(sidecar, "{{.State.Status}}") == "running", "")
    if sidecar:
        # B1: the serve config is written into the project, not bound from a file on the person's disk.
        serve = sh("docker", "exec", sidecar, "sh", "-c", 'cat "$TS_SERVE_CONFIG"', check=False)
        try:
            config = json.loads(serve.out)
        except ValueError:
            config = None
        r.check("phone: the sidecar reads its serve config, inside its own container", isinstance(config, dict)
                and config.get("TCP") == {"443": {"HTTPS": True}}
                and config.get("Web", {}).get("${TS_CERT_DOMAIN}:443", {}).get("Handlers", {}).get("/")
                == {"Proxy": "http://steward:8420"}, serve.out.strip()[:300] or serve.err.strip()[:300])
        r.equal("phone: no file of the person's is bound into the sidecar",
                inspect(sidecar, '{{range .Mounts}}{{if eq .Type "bind"}}{{.Source}} {{end}}{{end}}'), "")
    r.skip("phone: signing in and the certificate", "it needs a Tailscale account, and this run holds no secret")
    r.equal("phone: Turn off is taken", http.post("/api/phone/off")[0], 202)
    off = wait_for("phone access off", lambda: (p := http.get("/api/phone")[1]) and p.get("phase") == "off" and p,
                   timeout=180, every=3)
    r.equal("phone: off again, with no error", (off.get("phase"), off.get("error")), ("off", None))


API_HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,}", re.ASCII)
CLIENT_HOST = 'import anthropic; print(anthropic.Anthropic(api_key="not-a-key").base_url.host)'
PROBE = ("import os, sys, httpx\n"
         "print({k: v for k, v in os.environ.items() if 'PROXY' in k.upper() or 'CERT' in k.upper()})\n"
         "try:\n    print(httpx.get('https://' + sys.argv[1] + '/').status_code)\n"
         "except Exception as e:\n    print(repr(e), repr(e.__cause__))\n"
         "import anthropic\n"
         "try:\n    c = anthropic.Anthropic(api_key='not-a-key', max_retries=0, open_telemetry=False)\n"
         "    print(c.messages.count_tokens(model='claude-sonnet-4-5', messages=[{'role': 'user', 'content': 'hi'}]))\n"
         "except Exception as e:\n    print('sdk', repr(e), repr(e.__cause__), repr(e.__cause__.__cause__ if e.__cause__ else None))\n")
# The root goes onto every file of trust the gateway's own client may read: certifi's, and the system's
TRUST = ("import os, ssl, sys, certifi\n"
         "root = b'\\n' + sys.stdin.buffer.read()\n"
         "for f in {certifi.where(), ssl.get_default_verify_paths().cafile, '/etc/ssl/certs/ca-certificates.crt'}:\n"
         "    if f and os.path.isfile(f):\n"
         "        open(f, 'ab').write(root)\n"
         "        print('trusted in', f)\n")
LOOKUP = 'import socket, sys; print(" ".join(sorted({a[4][0] for a in socket.getaddrinfo(sys.argv[1], 443)})))'


def _fake_anthropic(folder: Path, gateway: str, steward_image: str) -> bool:
    """A stand-in for Anthropic's API on the gateway's own way out: a certificate authority made here, its root
    added to the gateway's trust (certifi's file and the system's, inside that one container), and a container that takes the API's
    name on the egress network. Nothing of the project the window wrote is changed.

    The driver names no real endpoint. The name is asked of the gateway's own client, inside its container
    (CLIENT_HOST builds one only to read its base_url, and sends nothing), and the stand-in takes that name. True
    only when, from inside the gateway, that name leads to the stand-in's address and to no other: the key is sent
    after that and not before."""
    host = sh("docker", "exec", gateway, "python", "-c", CLIENT_HOST, show=False).out.strip()
    if not API_HOST.fullmatch(host):
        raise RuntimeError(f"the gateway's client gave its host as {host!r}")
    certs = folder / "certs"
    certs.mkdir()
    sh("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-subj", "/CN=real-docker pass root",
       "-keyout", str(certs / "root.key"), "-out", str(certs / "root.pem"))
    sh("openssl", "req", "-newkey", "rsa:2048", "-nodes", "-subj", f"/CN={host}",
       "-keyout", str(certs / "leaf.key"), "-out", str(certs / "leaf.csr"))
    (certs / "san.cnf").write_text(f"subjectAltName=DNS:{host}\n")
    sh("openssl", "x509", "-req", "-in", str(certs / "leaf.csr"), "-CA", str(certs / "root.pem"), "-CAkey",
       str(certs / "root.key"), "-CAcreateserial", "-days", "2", "-extfile", str(certs / "san.cnf"),
       "-out", str(certs / "leaf.pem"))
    sh("chmod", "-R", "a+rX", str(certs))
    network = inspect(gateway, '{{range $name, $_ := .NetworkSettings.Networks}}{{$name}} {{end}}').split()
    egress = [n for n in network if n.endswith("gateway-egress")]
    if len(egress) != 1:
        raise RuntimeError(f"the gateway's networks are {network}")
    sh("docker", "run", "-d", "--name", "fake-anthropic", "--user", "0", "--network", egress[0], "--network-alias",
       host, "-v", f"{certs}:/certs:ro", "-v",
       f"{ROOT / 'tests/real_docker/fake_anthropic.py'}:/fake_anthropic.py:ro", "--entrypoint", "python", steward_image,
       "/fake_anthropic.py", "/certs/leaf.pem", "/certs/leaf.key")
    wait_for("the stand-in to listen", lambda: "LISTENING" in sh("docker", "logs", "fake-anthropic", show=False).out,
             timeout=30)
    sh("docker", "exec", "-u", "0", "-i", gateway, "python", "-c", TRUST, input=(certs / "root.pem").read_bytes())
    address = inspect("fake-anthropic", f'{{{{(index .NetworkSettings.Networks "{egress[0]}").IPAddress}}}}')
    leads_to = sh("docker", "exec", gateway, "python", "-c", LOOKUP, host, show=False, check=False).out.split()
    print(f"inside the gateway, its client's host leads to {leads_to}; the stand-in is at {address}", flush=True)
    return bool(address) and leads_to == [address]


def _ask(r: Report, http: Http, s: Steward, folder: Path) -> None:
    since = docker_now()
    r.equal("ask: Turn on is taken", http.post("/api/ask/on")[0], 202)
    ready = wait_for("the gateway to ask for its key", lambda: (p := http.get("/api/ask")[1])
                     and (p.get("phase") in ("key", "pair", "on") or p.get("error")) and p, timeout=1200, every=5)
    r.equal("ask: the gateway is downloaded, checked and started, and waits for its key",
            (ready.get("phase"), ready.get("error")), ("key", None))
    gateway = _service("gateway")
    if gateway is None:
        r.check("ask: the gateway's container is there", False, "")
        return
    if not r.check("ask: under the name its client calls, the gateway reaches the stand-in and nothing else",
                   _fake_anthropic(folder, gateway, inspect(_service("steward"), "{{.Config.Image}}")), ""):
        return                              # no key is sent, made up or not
    status, saved = http.call("POST", "/api/ask/key", raw=json.dumps({"key": FAKE_KEY}).encode(),
                              headers={"Content-Type": "application/json"})
    r.equal("ask: the key is saved, and the gateway's check with Anthropic's stand-in passes",
            (status, saved), (200, {"saved": True, "checked": True}))
    seen = sh("docker", "logs", "fake-anthropic", show=False).out
    if saved.get("checked") is not True:        # what the gateway itself says of the check, for the log
        said = sh("docker", "exec", gateway, "steward-gateway", "check", "--json", show=False, check=False)
        r.note("ask: the gateway's own check, run again", f"{said.code} {said.out.strip()[-400:]} {said.err.strip()[-400:]}")
        probe = sh("docker", "exec", gateway, "python", "-c", PROBE, sh("docker", "exec", gateway, "python", "-c", CLIENT_HOST, show=False).out.strip(), show=False, check=False)
        r.note("ask: a plain request from the gateway to the stand-in", f"{probe.code} {probe.out.strip()[-700:]} {probe.err.strip()[-500:]}")
        both = sh("docker", "logs", "fake-anthropic", show=False, check=False)
        r.note("ask: the stand-in's own words", f"{both.out.strip()[-500:]} | {both.err.strip()[-500:]}")
    want = f"key-sha256={sha256(FAKE_KEY.encode())}"
    r.check("ask: the key reached the stand-in, from the gateway, on both of the check's requests",
            f"REQUEST POST /v1/messages/count_tokens {want}" in seen and f"REQUEST POST /v1/messages {want}" in seen,
            seen.strip()[-300:])
    asked = [m[1] for line in events(since, "event=exec_create").splitlines()
             if (m := re.search(r"exec_create: (.*?) [0-9a-f]{64} \(", line)) and "set-key" in m[1]]
    r.equal("ask: Docker was asked to run set-key with no argument but its name", asked, ["steward-gateway set-key"])
    ids = sh("docker", "ps", "-aq", show=False).out.split()
    state = volume_path("steward-manager")
    texts = {"docker inspect of every container": sh("docker", "inspect", *ids, show=False).out,
             "docker events": events(since),
             "the Docker daemon's own log": daemon_log(since),
             "the window's volume": "\n".join(root_read(f"{state}/{f}").decode("utf-8", "replace")
                                              for f in root_list(state)) if state else ""}
    for cid in ids:
        name = inspect(cid, "{{.Name}}").lstrip("/")
        if name != "fake-anthropic":
            logs = sh("docker", "logs", cid, show=False, check=False)
            texts[f"docker logs {name}"] = logs.out + logs.err
    r.equal("ask: the key is in no docker inspect, log, event or file of the window's", holding(FAKE_KEY, texts), [])

    r.equal("ask: a pairing code is asked for", http.post("/api/ask/code")[0], 200)
    code = wait_for("the pairing code", lambda: http.get("/api/ask")[1].get("code"), timeout=60)
    status, paired = s.http.post("/api/install/gateway/pair", {"code": code})
    r.check("ask: typed into Steward, the code pairs it", status == 200, f"answered {status}: {paired}")
    on = wait_for("Ask to be on", lambda: (p := http.get("/api/ask")[1]) and p.get("phase") == "on" and p, timeout=120)
    r.equal("ask: the window says Ask is on, with no error and no note on the key",
            (on.get("phase"), on.get("error"), on.get("key_note")), ("on", None, None))
    r.skip("ask: a real question and its sent log", "it needs a real Anthropic key; the release gate's hand list has it")


def _update(r: Report, http: Http, s: Steward, tag: str, next_tag: str) -> None:
    before, data = s.snapshot(), volume_path("steward_steward-data")
    key = key_of(data)
    old_window = inspect(WINDOW, "{{.Id}}")
    r.equal("update: the check is on", http.call("PUT", "/api/settings", {"update_check": True})[0], 200)
    notice = wait_for("the notice of the next release", lambda: (u := http.get("/api/update")[1])
                      and u.get("notice") and u["notice"], timeout=300, every=5)
    r.equal("update: the window offers the next release", notice.get("version"), next_tag[1:])
    r.equal("update: Update is taken", http.post("/api/update", {"version": next_tag[1:]})[0], 202)

    def ended():
        try:
            p = http.get("/api/update/progress")[1]
        except OSError:
            return {"phase": "done", "error": None, "window": "gone"}      # the old window has closed
        return isinstance(p, dict) and (p.get("error") or (p.get("phase") == "done" and p.get("window"))) and p
    done = wait_for("the update to end", ended, timeout=1200, every=3)
    r.check("update: it ends done, and the window was replaced by its successor", done.get("phase") == "done"
            and done.get("error") is None and done.get("window") in ("replaced", "gone"), json.dumps(done)[:300])
    r.equal("update: Steward answers as the next release", s.wait(180).get("version"), next_tag[1:])
    r.equal("update: the same password signs in", s.login(USER, PASSWORD), 200)
    r.equal("update: the same books and rows", s.snapshot(), before)
    r.check("update: the key file is the same byte for byte", key_of(data) == key, "")
    digest = index_digest("steward-manager", next_tag)
    def successor():
        now = inspect(WINDOW, "{{.Id}} {{.Config.Image}} {{.State.Status}}").split()
        return now[0] != old_window and now
    new = wait_for("the successor to stand under the name", successor, timeout=120, every=3)
    r.equal("hand-over: steward-manager is now the next release's window, running", new[1:], [f"{MANAGER}@{digest}", "running"])
    r.equal("hand-over: it is labelled with the next release",
            inspect(WINDOW, f'{{{{index .Config.Labels "{WINDOW_LABEL}"}}}}'), next_tag)
    token = wait_for("the successor's address", lambda: WINDOW_ADDRESS.search(
        sh("docker", "logs", WINDOW, show=False, check=False).out), timeout=60)[1]
    status, state = window(token).get("/api/state")
    r.check("hand-over: the successor opens on the install it took over", status == 200 and state.get("tag") == next_tag
            and state["existing"]["own"] is True and state["running"] is True, f"answered {status}")
    def old_gone() -> bool:
        here = {w["name"]: w["state"] for w in windows_here()}
        return (here.get(WINDOW) == "running" and "steward-manager-next" not in here
                and here.get("steward-manager-previous", "exited") == "exited")
    stopped = happens("the old window to stop", old_gone, timeout=HANDED_S + 60, every=5)
    here = {w["name"]: w["state"] for w in windows_here()}
    r.check("hand-over: within its two minutes the old window stops running, and none stands as next", stopped,
            json.dumps(here))
    r.note("hand-over: steward-manager-previous", "kept, stopped, until the window is next opened"
           if "steward-manager-previous" in here else "already removed")


def _flows(r: Report, tag: str, next_tag: str | None) -> None:
    folder = work("release-flows")
    code, _, token = paste(the_line(tag, index_digest("steward-manager", tag)))
    if not r.check("the line starts the window", code == 0 and token is not None, f"exit {code}"):
        return
    http = window(token)
    s = start_steward(r, http, tag)
    seed(s)
    _phone(r, http)
    _ask(r, http, s, folder)
    if next_tag is None:
        r.skip("the update and the window's hand-over", "no next_tag was given")
    else:
        _update(r, http, s, tag, next_tag)


# Adopting a 0.1.2 install


def _adopt(r: Report, tag: str, next_tag: str | None) -> None:
    root = work("release-adopt")
    archive = subprocess.run(["git", "archive", OLD_COMMIT, "deploy"], cwd=ROOT, capture_output=True, check=True).stdout
    subprocess.run(["tar", "-x", "-C", str(root)], input=archive, check=True)
    deploy = root / "deploy"
    (deploy / ".env").write_bytes((deploy / ".env.example").read_bytes())
    os.chmod(deploy / ".env", 0o600)
    (deploy / "data").mkdir()
    sh("sudo", "chown", "1000:1000", str(deploy / "data"))
    c = Compose(deploy)
    setup = c.setup_token(before_up=True)       # 0.1.2's quick start: the link first, then up
    c("up", "-d", timeout=1500)
    s = Steward()
    r.equal("old: the published 0.1.2 answers, from 0.1.2's own compose.yml and ./data", s.wait().get("version"), OLD)
    r.equal("old: the first account is made", s.make_first(setup, USER, PASSWORD, email="alex@example.com")[0], 200)
    seed(s)
    before, data, steward_id = s.snapshot(), str(deploy / "data"), c.container()

    def facts() -> dict:
        return {"key": sha256(key_of(data)), "compose.yml": sha256((deploy / "compose.yml").read_bytes()),
                ".env": sha256((deploy / ".env").read_bytes()), "config": c("config", "--hash", "*").out,
                "files": [f for f in root_list(data) if not f.endswith(("-wal", "-shm"))],
                "container": inspect(steward_id, "{{.Id}} {{.State.Status}} {{.RestartCount}} {{.State.StartedAt}}")}
    was = facts()

    code, _, token = paste(the_line(tag, index_digest("steward-manager", tag)))
    if not r.check("the line starts the window beside the 0.1.2 install", code == 0 and token is not None, f"exit {code}"):
        return
    http = window(token)
    status, state = http.get("/api/state")
    offered = state.get("adoptable") if status == 200 else None
    r.check("adopt: the window offers to manage the earlier install, and starts no second one", offered is not None
            and state["existing"]["own"] is False and state.get("adopt_blocked") is None, json.dumps(state)[:400])
    if offered is None:
        return
    r.note("adopt: what it shows of the install", json.dumps(offered))
    status, view = http.post("/api/adopt", {"name": offered["name"]})
    r.check("adopt: Manage it is taken", status == 200, f"answered {status}: {view}")
    r.equal("adopt: its folder, key, compose.yml, .env, resolved config and container are as they were", facts(), was)
    status, state = http.get("/api/state")
    r.check("adopt: the window now shows it as the install it manages, running", status == 200
            and state.get("adopted") is not None and state["running"] is True, json.dumps(state.get("adopted"))[:300])
    r.equal("adopt: it updates by hand", http.get("/api/update")[1].get("by_hand"), True)
    r.equal("adopt: the same password signs in", s.login(USER, PASSWORD), 200)
    r.equal("adopt: the same books and rows", s.snapshot(), before)
    r.equal("adopt: Stop managing it here is taken", http.call("DELETE", "/api/adopt")[0], 200)
    status, state = http.get("/api/state")
    r.check("adopt: stopped managing, the install is offered again and still runs", status == 200
            and state.get("adopted") is None and state.get("adoptable") is not None, "")
    r.equal("adopt: and nothing of it changed", facts(), was)
