"""Fakes for the manager (simple install 3a), shared by its tests and web/e2e/manager_server.py: Docker's Engine API
and ghcr.io behind an httpx2.MockTransport, a Compose that records its verbs, and a cosign check that passes or
refuses as told. Nothing here reaches a real Docker daemon, a registry or cosign."""
import hashlib
import io
import json
import re
import socket
import struct
import tarfile
import threading
from dataclasses import dataclass
from pathlib import Path

import httpx2
import pytest
import yaml

from steward_manager.compose import MANAGER_ONLY, ComposeError
from steward_manager.engine import API, FREE_SCRIPT, LOOK_SCRIPT, RUNS_IN, ExecCmd
from steward_manager.project import manager_only, pinned_ollama, pinned_tailscale
from steward_manager.verify import NotSigned

GIB = 2**30
ROOT = Path(__file__).resolve().parents[1]


class _OverrideLoader(yaml.SafeLoader):
    """YAML's safe loader, with Compose's `!override` read as the plain list it tags."""


_OverrideLoader.add_constructor("!override", lambda loader, node: loader.construct_sequence(node, deep=True))


def read_override(path) -> dict:
    """The manager's compose.manager.yml as data. It is JSON but for one `!override` list, while phone access is on."""
    return yaml.load(Path(path).read_text(encoding="utf-8"), Loader=_OverrideLoader)

# The Tailscale sidecar of phone access, as compose.yml pins it, and what it prints before it is signed in.
TAILSCALE_ID = "0" * 64
TAILSCALE_DIGEST = pinned_tailscale(ROOT / "deploy" / "compose.yml")[1]
TAILSCALE_IMAGE = f"tailscale/tailscale@{TAILSCALE_DIGEST}"
TAILSCALE_LOGIN = "https://login.tailscale.com/a/1a2b3c4d5e"
TAILSCALE_LOG = (b"boot: starting tailscaled\n"
                 b"To authenticate, visit:\n\n\t" + TAILSCALE_LOGIN.encode() + b"\n")

# Ask's gateway, Ollama on an NVIDIA card and the one-shot model pull, as the manager's project runs them.
GATEWAY_ID = "9" * 64
GATEWAY_DIGEST = "sha256:" + "4" * 64
GATEWAY_IMAGE = f"ghcr.io/steward-money/steward-gateway@{GATEWAY_DIGEST}"
OLLAMA_ID = "6a" * 32
OLLAMA_IMAGE = "@".join(pinned_ollama(ROOT / "deploy" / "compose.yml"))
PULL_ID = "7b" * 32
# What the gateway prints for each GW_* command (Tasks 1 to 3), as (exit code, stdout): nothing set up yet.
GATEWAY_ANSWERS: dict[ExecCmd, tuple] = {
    ExecCmd.GW_STATUS: (0, json.dumps({"key": False, "paired": False, "pair_waiting": False, "ollama": {
        "where": "docker", "answering": False, "models": {"sorting": False, "scans": False}}}) + "\n"),
    ExecCmd.GW_SET_KEY: (0, "Saved the key in /etc/steward-gateway/gateway.env. Run steward-gateway check to test it.\n"),
    ExecCmd.GW_CHECK: (0, '{"ok": true}\n'),
    ExecCmd.GW_REMOVE_KEY: (0, '{"removed": true}\n'),
    ExecCmd.GW_PAIR: (0, '{"code": "K7M-4QX", "minutes": 10}\n'),
    ExecCmd.GW_EVAL_NAMES: (0, json.dumps({"device": "cpu", "threads": 4, "questions": 12, "question_p50_ms": 84.0,
                                           "question_p95_ms": 120.5, "long_p50_ms": 300.1, "long_p95_ms": 340.0}) + "\n"),
    ExecCmd.GW_EVAL_SORTING: (0, json.dumps({"model": "qwen3.5:9b-q4_K_M", "rows": 50, "batch_ms": 4100.0,
                                             "single_p95_ms": 310.0, "accuracy": 0.9, "coverage": 0.8,
                                             "gpu": True}) + "\n"),
    ExecCmd.GW_OLLAMA_APP: (0, '{"answering": false, "version": null}\n'),
    ExecCmd.GW_PULL_SORTING: (0, '{"ok": true, "why": null}\n'),
    ExecCmd.GW_PULL_SCANS: (0, '{"ok": true, "why": null}\n'),
    ExecCmd.GW_PULL_STATUS: (0, '{"state": "none"}\n'),
    ExecCmd.GW_PULL_CANCEL: (0, "{}\n"),
}
assert set(GATEWAY_ANSWERS) == {c for c in ExecCmd if RUNS_IN[c] == "gateway"}
_HEALTH = {"healthy": "Up 2 minutes (healthy)", "unhealthy": "Up 20 minutes (unhealthy)",
           "starting": "Up 5 seconds (health: starting)"}


def _compose_labels(service: str) -> dict:
    from steward_manager.project import LABEL
    return {"com.docker.compose.project": "steward", "com.docker.compose.service": service, LABEL: "1"}


def _volume(name: str, at: str) -> dict:
    return {"Type": "volume", "Name": name, "Source": "", "Destination": at}


def tailscale_status(backend: str = "Running", *, name: str = "steward.tail1234.ts.net", magic_dns: bool = True,
                     https: bool = True, auth_url: str = "", tailnet: str = "alex@example.com",
                     key_expiry: object = ...) -> str:
    """`tailscale status --json` as the sidecar prints it, cut to what the manager reads: the backend's state, this
    device's MagicDNS name (with Tailscale's trailing dot), the tailnet, whether MagicDNS and HTTPS certificates are
    on, and the sign-in link while it needs one."""
    suffix = name.split(".", 1)[1] if "." in name else ""
    me = {"DNSName": f"{name}." if name else "", "HostName": name.split(".")[0], "Online": backend == "Running"}
    if key_expiry is not ...:
        me["KeyExpiry"] = key_expiry
    return json.dumps({
        "BackendState": backend, "AuthURL": auth_url, "Self": me,
        "MagicDNSSuffix": suffix,
        "CurrentTailnet": {"Name": tailnet, "MagicDNSSuffix": suffix, "MagicDNSEnabled": magic_dns},
        "CertDomains": [name] if https and name else None}) + "\n"


def frame(stream: int, data: bytes) -> bytes:
    """One frame of Docker's multiplexed stream: stream 1 is stdout, 2 is stderr."""
    return struct.pack(">BxxxL", stream, len(data)) + data


def multiplexed(stdout: bytes = b"", stderr: bytes = b"") -> bytes:
    return (frame(1, stdout) if stdout else b"") + (frame(2, stderr) if stderr else b"")


def _bytes(value: str | bytes) -> bytes:
    return value.encode() if isinstance(value, str) else value


def _error(status: int, message: str) -> httpx2.Response:
    return httpx2.Response(status, json={"message": message})


class FakeDocker:
    """Docker's Engine API, held in memory. Tests and the e2e server set the world (info, containers, volumes, images,
    exec answers, pull lines, the probe's answer, failures) and read back every request it was sent."""

    def __init__(self) -> None:
        self.info: dict = {"NCPU": 8, "MemTotal": 16 * GIB, "Architecture": "x86_64",
                           "KernelVersion": "6.8.0-generic", "OperatingSystem": "Ubuntu 24.04 LTS"}
        self.containers: list[dict] = []          # as GET /containers/json gives them
        self.volumes: list[dict] = []             # as GET /volumes gives them
        self.images: set[str] = set()             # references pulled so far
        self.container_logs: dict[str, bytes] = {}    # a container's id -> its multiplexed log
        # An ExecCmd -> (exit code, stdout) or (exit code, stdout, stderr); unanswered commands exit 0 with nothing.
        self.exec_answers: dict[ExecCmd, tuple] = {}
        self.pull_lines: list[dict] = [
            {"status": "Pulling from steward-money/steward", "id": "v0.2.0"},
            {"status": "Downloading", "id": "l1", "progressDetail": {"current": 100, "total": 300}},
            {"status": "Downloading", "id": "l2", "progressDetail": {"current": 50, "total": 700}},
            {"status": "Download complete", "id": "l1"},
            {"status": "Downloading", "id": "l2", "progressDetail": {"current": 700, "total": 700}},
            {"status": "Pull complete", "id": "l2"},
            {"status": "Digest: sha256:" + "a" * 64},
        ]
        self.probe_answer: tuple = (0, b"", b"")   # the probe container's (exit code, stdout, stderr)
        self.look_answer: tuple = (0, b"", b"")    # the restore folder look's, as probe_answer
        # The free-disk look's, as probe_answer: the bytes free on the disk the folder it was shown is on (20 GiB).
        self.free_answer: tuple = (0, b"21474836480\n", b"")
        # A runner's answer by its ExecCmd, as exec_answers: (exit code, stdout) or (exit code, stdout, stderr).
        self.run_answers: dict[ExecCmd, tuple] = {}
        self.archive: bytes = b""                 # what GET /containers/{id}/archive answers: a tar built in the test
        # Answers that depend on more than the command, when set: exec_hook(container id, cmd) and run_hook(runner id,
        # cmd, create body) give an answer as above, or None for the usual one. exec_env is the Env of the exec being
        # answered, for an exec_hook that needs it.
        self.exec_hook = None
        self.run_hook = None
        self.exec_env: list[str] = []
        # The Tailscale sidecar's answers to TS_STATUS, in order, the last one repeating (see `tailscale_status`).
        # Empty: exec_answers'. Only the sidecar has a `tailscale`; any other container can't run it.
        self.ts_status: list[str | bytes] = []
        # The gateway's answer to each GW_* command, as exec_answers. Only the gateway has a `steward-gateway`.
        self.gateway_answers: dict[ExecCmd, tuple] = dict(GATEWAY_ANSWERS)
        self.requests: list[httpx2.Request] = []
        self.execs: list[dict] = []               # {"container", "cmd", "env"} for each exec made
        self.created: list[str] = []
        self.created_bodies: dict[str, dict] = {}     # a created container's id -> its create body
        self.stopped: list[str] = []
        self.started: list[str] = []
        self.removed_containers: list[str] = []
        self.removed_images: list[str] = []
        # What a container created under a name (the setup window) has printed, once it is started.
        self.window_lines: bytes = b""
        # The ids Docker gives the next containers created under a name, in order; empty: an id as any other gets.
        # A setup window finds itself by its id (its HOSTNAME is the first 12 characters), which is hex.
        self.named_ids: list[str] = []
        self.renamed: list[tuple[str, str]] = []      # (id, new name) for each rename that passed
        self.answered: list[tuple[httpx2.Request, int]] = []     # each request with the status it was answered
        self._once: list[tuple[str, re.Pattern, int, str]] = []  # fail_once: failures that happen one time
        self._writes_left: int | None = None          # crash_after: how many more writes pass
        self._failures: list[tuple[str, re.Pattern, int, str]] = []
        self._unreachable: set[str] = set()           # bind sources that aren't there (see `unreachable`)
        self._unbindable: set[str] = set()            # bind sources Docker can't make either (see `unbindable`)
        # Each missing source Docker made inside itself because the mount asked for it (CreateMountpoint).
        self.made_in_docker: list[str] = []
        self._exec_ids: dict[str, tuple] = {}
        self.transport = httpx2.MockTransport(self)

    # The world

    def add_container(self, id: str, image: str, *, names: tuple[str, ...] = (), labels: dict | None = None,
                      state: str = "running", mounts: tuple[dict, ...] = (), image_id: str = "",
                      status: str = "") -> None:
        """`mounts` as Docker gives them: {"Type", "Name" (volumes only), "Source", "Destination"}. `status` is the
        list's Status, such as "Up 2 minutes (healthy)"."""
        self.containers.append({"Id": id, "Names": [f"/{n}" for n in names] or [f"/{id}"], "Image": image,
                                "ImageID": image_id, "Labels": labels or {}, "State": state,
                                "Status": status or ("Up 2 minutes" if state == "running" else "Exited (0)"),
                                "Mounts": list(mounts)})

    def add_volume(self, name: str, labels: dict | None = None) -> None:
        self.volumes.append({"Name": name, "Labels": labels, "Driver": "local",
                             "Mountpoint": f"/var/lib/docker/volumes/{name}/_data"})

    def add_sidecar(self, *, id: str = "", state: str = "running", log: bytes = TAILSCALE_LOG) -> None:
        """The Tailscale sidecar of phone access as the manager's `compose up` makes it: compose.yml's tailscale
        service in the project named steward, labelled as the manager's, its state in the steward_tailscale-state
        volume, and `log` as what it printed (by default, Tailscale's sign-in link)."""
        from steward_manager.project import LABEL
        id = id or TAILSCALE_ID
        self.containers = [c for c in self.containers if c["Id"] != id]
        self.add_container(id, TAILSCALE_IMAGE, names=("steward-tailscale-1",), state=state,
                           labels={"com.docker.compose.project": "steward", "com.docker.compose.service": "tailscale",
                                   LABEL: "1"},
                           mounts=({"Type": "volume", "Name": "steward_tailscale-state", "Source": "",
                                    "Destination": "/var/lib/tailscale"},))
        self.container_logs[id] = multiplexed(log)
        if not any(v["Name"] == "steward_tailscale-state" for v in self.volumes):
            self.add_volume("steward_tailscale-state", {"com.docker.compose.project": "steward",
                                                        "com.docker.compose.volume": "tailscale-state"})

    def _is_sidecar(self, container_id: str) -> bool:
        return self._is_service(container_id, "tailscale")

    def _is_service(self, container_id: str, service: str) -> bool:
        return any(c["Id"] == container_id and c["Labels"].get("com.docker.compose.service") == service
                   for c in self.containers)

    def _add_volumes(self, *keys: str) -> None:
        for key in keys:
            if not any(v["Name"] == f"steward_{key}" for v in self.volumes):
                self.add_volume(f"steward_{key}", {"com.docker.compose.project": "steward",
                                                   "com.docker.compose.volume": key})

    def add_gateway(self, state: str = "running", health: str | None = "healthy", image: str = GATEWAY_IMAGE) -> None:
        """Ask's gateway as the manager's `compose up` makes it: compose.yml's gateway service in the project named
        steward, labelled as the manager's, on its three volumes. `health` is what the list's Status says of its
        healthcheck while it runs ("healthy", "unhealthy", "starting", or None for none yet)."""
        self.containers = [c for c in self.containers if c["Id"] != GATEWAY_ID]
        self.add_container(GATEWAY_ID, image, names=("steward-gateway-1",), state=state,
                           labels=_compose_labels("gateway"),
                           status=_HEALTH[health] if state == "running" and health else "",
                           mounts=(_volume("steward_gateway-config", "/etc/steward-gateway"),
                                   _volume("steward_gateway-state", "/var/lib/steward-gateway"),
                                   _volume("steward_gateway-models", "/var/cache/steward-gateway")))
        self._add_volumes("gateway-config", "gateway-state", "gateway-models")

    def add_ollama(self, state: str = "running") -> None:
        """Ollama on an NVIDIA card (compose.yml's ollama-gpu), labelled as the manager's, on its models volume."""
        self.containers = [c for c in self.containers if c["Id"] != OLLAMA_ID]
        self.add_container(OLLAMA_ID, OLLAMA_IMAGE, names=("steward-ollama-gpu-1",), state=state,
                           labels=_compose_labels("ollama-gpu"), mounts=(_volume("steward_ollama-models", "/root/.ollama"),))
        self._add_volumes("ollama-models")

    def add_pull(self, model: str, log: bytes = b"", state: str = "running") -> None:
        """compose.yml's one-shot ollama-pull as `compose run -d --rm ollama-pull <model>` starts it, labelled as the
        manager's, with `log` as what `ollama pull` has printed so far."""
        self.containers = [c for c in self.containers if c["Id"] != PULL_ID]
        self.add_container(PULL_ID, OLLAMA_IMAGE, names=("steward-ollama-pull-run-1a2b3c4d5e6f",), state=state,
                           labels=_compose_labels("ollama-pull") | {"com.docker.compose.oneoff": "True"},
                           mounts=(_volume("steward_ollama-models", "/root/.ollama"),))
        self.containers[-1]["Command"] = f"/bin/sh -c '...' ollama-pull {model}"
        self.container_logs[PULL_ID] = multiplexed(log)
        self._add_volumes("ollama-models")

    def fail_on(self, method: str, path: str, status: int, message: str) -> None:
        """Answer `method` on a path (after /v1.44, a regular expression matched whole) with Docker's error body."""
        self._failures.append((method, re.compile(path), status, message))

    def fail_once(self, method: str, path: str, status: int, message: str) -> None:
        """As `fail_on`, for the next matching request only."""
        self._once.append((method, re.compile(path), status, message))

    def unreachable(self, source: str) -> None:
        """Nothing is at `source` inside Docker, nor under it (the Windows drives aren't under this root). As the
        real engine answers: a mount without CreateMountpoint is refused at the create (400), and one with it is
        taken, the path made inside Docker (`made_in_docker`), never on the person's computer."""
        self._unreachable.add(source)

    def unbindable(self, source: str) -> None:
        """As `unreachable`, and Docker can't make `source` either: a container that mounts it with CreateMountpoint
        is created, and its start is Docker's 500."""
        self._unreachable.add(source)
        self._unbindable.add(source)

    def full_disk(self) -> None:
        """Docker's disk fills during a pull: the download goes some way, then ends with Docker's own error line."""
        self.pull_lines = [
            {"status": "Downloading", "id": "l1", "progressDetail": {"current": 100, "total": 300}},
            {"error": "failed to register layer: write /var/lib/docker/overlay2/l1/diff/app/steward.bin: "
                      "no space left on device"}]

    def _under(self, source: str, roots: set[str]) -> bool:
        return any(source == u or source.startswith(u + "/") for u in roots)

    def crash_after(self, n: int) -> None:
        """Let `n` more writes (any request that isn't a GET) pass, then raise Crash on each one after: the window's
        process ended there, and nothing it would have done next happens."""
        self._writes_left = n

    def stop_crashing(self) -> None:
        self._writes_left = None

    # What was sent

    @property
    def paths(self) -> list[str]:
        return [r.url.path for r in self.requests]

    def bodies(self, method: str, path: str) -> list[dict]:
        return [json.loads(r.content) for r in self.requests if r.method == method and r.url.path == API + path]

    def _cmd(self, container_id: str) -> ExecCmd | None:
        """The ExecCmd a created container runs, when it is a runner."""
        body = self.created_bodies.get(container_id, {})
        return next((c for c in ExecCmd if list(c.value) == body.get("Cmd")), None)

    # The Engine API

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        response = self._answer_to(request)
        self.answered.append((request, response.status_code))
        return response

    def _answer_to(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if not request.url.path.startswith(API + "/"):
            return _error(400, "client version is missing or not supported")
        method, path = request.method, request.url.path.removeprefix(API)
        if method != "GET" and self._writes_left is not None:
            if self._writes_left == 0:
                raise Crash(f"{method} {path}")
            self._writes_left -= 1
        for m, pattern, status, message in self._failures:
            if m == method and pattern.fullmatch(path):
                return _error(status, message)
        for once in self._once:
            if once[0] == method and once[1].fullmatch(path):
                self._once.remove(once)
                return _error(once[2], once[3])
        params = request.url.params
        if (method, path) == ("GET", "/info"):
            return httpx2.Response(200, json=self.info)
        if (method, path) == ("GET", "/containers/json"):
            every = params.get("all") in ("1", "true")
            return httpx2.Response(200, json=[c for c in self.containers if every or c["State"] == "running"])
        if (method, path) == ("GET", "/volumes"):
            return httpx2.Response(200, json={"Volumes": self.volumes, "Warnings": None})
        if (method, path) == ("POST", "/images/create"):
            return self._pull(params["fromImage"])
        if method == "DELETE" and path.startswith("/images/"):
            return self._remove_image(path.removeprefix("/images/"))
        if (method, path) == ("POST", "/containers/create"):
            body = json.loads(request.content)
            image = body.get("Image", "")
            for mount in (body.get("HostConfig") or {}).get("Mounts") or ():
                source = mount.get("Source") or ""
                if mount.get("Type") != "bind" or not self._under(source, self._unreachable):
                    continue
                if not (mount.get("BindOptions") or {}).get("CreateMountpoint"):
                    return _error(400, "invalid mount config for type \"bind\": bind source path does not exist: "
                                  + source)
                if not self._under(source, self._unbindable):
                    self.made_in_docker.append(source)
            # Creating a container never pulls. The gateway's image by digest is tracked in `images`, so one Docker
            # doesn't have (pruned, or never pulled) is its 404; other images are taken as there.
            if image.startswith(GATEWAY_IMAGE.split("@")[0] + "@") and image not in self.images:
                return _error(404, f"No such image: {image}")
            name = params.get("name")
            if name is not None and any(f"/{name}" in c["Names"] for c in self.containers):
                return _error(409, f'Conflict. The container name "/{name}" is already in use by another container.')
            id = self.named_ids.pop(0) if name is not None and self.named_ids else f"probe{len(self.created) + 1}"
            self.created.append(id)
            self.created_bodies[id] = body
            if name is not None:        # made to be kept, so Docker lists it: created, not yet started
                self.add_container(id, image, names=(name,), labels=body.get("Labels"), state="created")
            return httpx2.Response(201, json={"Id": id, "Warnings": []})
        if method == "POST" and (m := re.fullmatch(r"/containers/([^/]+)/rename", path)):
            listed = next((c for c in self.containers if c["Id"] == m[1]), None)
            name = params.get("name", "")
            if listed is None:
                return _error(404, f"No such container: {m[1]}")
            if listed["Names"] == [f"/{name}"]:
                return _error(400, "Renaming a container with the same name as its current name")
            if any(f"/{name}" in c["Names"] for c in self.containers if c is not listed):
                return _error(409, f'Conflict. The container name "/{name}" is already in use by another container.')
            listed["Names"] = [f"/{name}"]
            self.renamed.append((m[1], name))
            return httpx2.Response(204)
        if m := re.fullmatch(r"/containers/([^/]+)/(exec|start|stop|wait|logs|archive)", path):
            return self._container(method, m[1], m[2], request)
        if method == "DELETE" and (m := re.fullmatch(r"/containers/([^/]+)", path)):
            listed = next((c for c in self.containers if c["Id"] == m[1]), None)
            if listed is not None:
                if listed["State"] == "running" and params.get("force") not in ("1", "true"):
                    return _error(409, "cannot remove container: container is running: stop the container before "
                                       "removing or force remove")
                self.containers.remove(listed)
            elif m[1] in self.removed_containers:      # a kept container removed a second time: Docker's 404
                return _error(404, f"No such container: {m[1]}")
            self.removed_containers.append(m[1])
            return httpx2.Response(204)
        if m := re.fullmatch(r"/exec/([^/]+)/(start|json)", path):
            code, stdout, stderr = self._exec_ids[m[1]]
            if m[2] == "start":
                return httpx2.Response(200, content=multiplexed(stdout, stderr))
            return httpx2.Response(200, json={"ExitCode": code, "Running": False})
        return _error(404, f"page not found: {method} {path}")

    def _pull(self, ref: str) -> httpx2.Response:
        if not any("error" in line for line in self.pull_lines):
            self.images.add(ref)
        return httpx2.Response(200, content="\r\n".join(json.dumps(line) for line in self.pull_lines).encode())

    def _remove_image(self, ref: str) -> httpx2.Response:
        if ref not in self.images:
            return _error(404, f"No such image: {ref}")
        self.images.discard(ref)
        self.removed_images.append(ref)
        return httpx2.Response(200, json=[{"Untagged": ref}, {"Deleted": ref.split("@")[-1]}])

    def _container(self, method: str, id: str, action: str, request: httpx2.Request) -> httpx2.Response:
        if (method, action) == ("POST", "exec"):
            body = json.loads(request.content)
            cmd = next((c for c in ExecCmd if list(c.value) == body["Cmd"]), None)
            self.exec_env = body.get("Env", [])
            hooked = self.exec_hook(id, cmd) if cmd and self.exec_hook else None
            if not hooked and cmd is ExecCmd.TS_STATUS:
                if not self._is_sidecar(id):
                    hooked = (126, b"", b'exec: "tailscale": executable file not found in $PATH')
                elif self.ts_status:
                    hooked = (0, self.ts_status.pop(0) if len(self.ts_status) > 1 else self.ts_status[0])
            if not hooked and cmd is not None and RUNS_IN[cmd] == "gateway":
                hooked = (self.gateway_answers.get(cmd, (0, b"")) if self._is_service(id, "gateway")
                          else (126, b"", b'exec: "steward-gateway": executable file not found in $PATH'))
            answer = hooked or (self.exec_answers.get(cmd, (0, b"")) if cmd else (126, b"", b"not an ExecCmd"))
            code, stdout, stderr = (*answer, b"")[:3]
            exec_id = f"exec{len(self._exec_ids) + 1}"
            self._exec_ids[exec_id] = (code, _bytes(stdout), _bytes(stderr))
            self.execs.append({"container": id, "cmd": cmd, "env": body.get("Env", [])})
            return httpx2.Response(201, json={"Id": exec_id})
        if (method, action) == ("POST", "start"):
            for mount in (self.created_bodies.get(id, {}).get("HostConfig") or {}).get("Mounts") or ():
                if mount.get("Type") == "bind" and self._under(mount.get("Source") or "", self._unbindable):
                    return _error(500, f"error while creating mount source path '{mount['Source']}': mkdir "
                                  f"{mount['Source']}: read-only file system")
        if (method, action) in (("POST", "start"), ("POST", "stop")):
            (self.started if action == "start" else self.stopped).append(id)
            for c in self.containers:
                if c["Id"] == id:
                    c["State"] = "running" if action == "start" else "exited"
            return httpx2.Response(204)
        if (method, action) == ("POST", "wait"):
            return httpx2.Response(200, json={"StatusCode": self._answer(id)[0]})
        if (method, action) == ("GET", "logs"):
            kept = next((c for c in self.containers if c["Id"] == id and id in self.created), None)
            if kept is not None:
                return httpx2.Response(200, content=multiplexed(self.window_lines) if kept["State"] == "running"
                                       else b"")
            if id in self.created:
                _, stdout, stderr = self._answer(id)
                return httpx2.Response(200, content=multiplexed(_bytes(stdout), _bytes(stderr)))
            return httpx2.Response(200, content=self.container_logs.get(id, b""))
        if (method, action) == ("GET", "archive"):
            return httpx2.Response(200, content=self.archive, headers={"Content-Type": "application/x-tar"})
        return _error(404, f"page not found: {method} {action}")

    def _answer(self, container_id: str) -> tuple:
        """A created container's (exit code, stdout, stderr): a runner's by its command, else the probe's."""
        cmd = self._cmd(container_id)
        hooked = self.run_hook(container_id, cmd, self.created_bodies[container_id]) if cmd and self.run_hook else None
        script = self.created_bodies[container_id].get("Cmd")
        answer = hooked or (self.run_answers.get(cmd, (0, b"")) if cmd else
                            self.look_answer if script == ["python", "-c", LOOK_SCRIPT] else
                            self.free_answer if script == ["python", "-c", FREE_SCRIPT] else self.probe_answer)
        return (*answer, b"")[:3]


def tar_of(top: str, members: list[tuple[str, bytes | str]]) -> bytes:
    """A tar as Docker's archive endpoint gives a folder: every name under `top`. A str member is a symlink to it."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w") as tar:
        for name, content in members:
            info = tarfile.TarInfo(f"{top}/{name}")
            if isinstance(content, str):
                info.type, info.linkname = tarfile.SYMTYPE, content
                tar.addfile(info)
            else:
                info.size = len(content)
                tar.addfile(info, io.BytesIO(content))
    return out.getvalue()


class FakeRawDocker(FakeDocker):
    """FakeDocker that also speaks the hijacked exec start on a socket pair, as Docker does on its socket: it reads the
    request, answers 101 (or `start_status`), takes the input until the client half-closes, then writes the exec's
    multiplexed output and closes. With `hang`, it answers nothing after the request."""

    def __init__(self) -> None:
        super().__init__()
        self.stdin = b""
        self.raw_requests: list[dict] = []        # {"head": the request line and headers, "body": its JSON}
        self.start_status = 101
        self.hang = False
        self._threads: list[threading.Thread] = []
        self._held: list[socket.socket] = []

    @property
    def request_bodies(self) -> list:
        """Every body sent to Docker: the API's JSON bodies and the hijacked start's head and body."""
        return [json.loads(r.content) for r in self.requests if r.content] + self.raw_requests

    def connect(self) -> socket.socket:
        client, server = socket.socketpair()
        t = threading.Thread(target=self._serve, args=(server,), daemon=True)
        self._threads.append(t)
        t.start()
        return client

    def close(self) -> None:
        for s in self._held:
            s.close()
        for t in self._threads:
            t.join(5)

    def _serve(self, sock: socket.socket) -> None:
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = sock.recv(4096)
            if not chunk:
                sock.close()
                return
            buf += chunk
        head, rest = buf.split(b"\r\n\r\n", 1)
        lines = head.decode().split("\r\n")
        length = int(dict(line.split(": ", 1) for line in lines[1:]).get("Content-Length", "0"))
        while len(rest) < length:
            rest += sock.recv(4096)
        body, stdin = rest[:length], rest[length:]
        self.raw_requests.append({"head": lines, "body": json.loads(body) if body else None})
        if self.hang:
            self._held.append(sock)
            return
        if self.start_status not in (101, 200):
            message = json.dumps({"message": "No such exec instance"}).encode()
            sock.sendall(f"HTTP/1.1 {self.start_status} Not Found\r\nContent-Type: application/json\r\n"
                         f"Content-Length: {len(message)}\r\n\r\n".encode() + message)
            sock.close()
            return
        sock.sendall(b"HTTP/1.1 101 UPGRADED\r\nContent-Type: application/vnd.docker.raw-stream\r\n"
                     b"Connection: Upgrade\r\nUpgrade: tcp\r\n\r\n")
        while chunk := sock.recv(4096):
            stdin += chunk
        self.stdin = stdin
        exec_id = re.fullmatch(rf"POST {re.escape(API)}/exec/([^/]+)/start HTTP/1.1", lines[0])[1]
        _, stdout, stderr = self._exec_ids[exec_id]
        sock.sendall(multiplexed(stdout, stderr))
        sock.close()


class FakeUvicorn:
    """uvicorn.Server for the window's serve(), recorded; it serves nothing and opens no port. Each run() is kept as
    (the app, what the server was set up with), and `servers` holds each server made, whose should_exit the window
    sets to close itself."""

    def __init__(self, then=None) -> None:
        self.calls: list[tuple] = []
        self.servers: list = []
        self.then = then

    def __call__(self, config):
        outer = self

        class Server:
            should_exit = False

            def run(self) -> None:
                outer.calls.append((config.app, {"host": config.host, "port": config.port,
                                                 "access_log": config.access_log, "log_config": config.log_config}))
                if outer.then:
                    outer.then(config.app)

        self.servers.append(Server())
        return self.servers[-1]


class FakeCompose:
    """Compose's four verbs, recorded, with the profiles each `up` and `stop` named in `profiles` (verb, profiles). A
    verb set to fail raises ComposeError with the given output. `up` and `run_pull` check the project first, as
    Compose does: each check's profiles are kept in `checks` (it is no verb, so it isn't among `calls`), and after
    unsafe() it refuses the project, before the verb is recorded."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.profiles: list[tuple[str, tuple[str, ...]]] = []
        self.failures: dict[str, str] = {}
        self.ps_answer: list[dict] = []
        self.runs: list[tuple[str, str]] = []     # each one-shot `run`: (service, model)
        self.checks: list[tuple[str, ...]] = []
        self._unsafe = False

    def fail_up_with(self, output: str | None) -> None:
        if output is None:
            self.failures.pop("up", None)
        else:
            self.failures["up"] = output

    def unsafe(self) -> None:
        """From now on the project asks Docker for a path only the manager has."""
        self._unsafe = True

    def check(self, profiles=()) -> None:
        self.checks.append(tuple(profiles))
        if self._unsafe:
            raise ComposeError(MANAGER_ONLY)

    def _call(self, verb: str) -> None:
        self.calls.append(verb)
        if verb in self.failures:
            raise ComposeError(self.failures[verb])

    def up(self, profiles=()) -> None:
        self.check(profiles)
        self.profiles.append(("up", tuple(profiles)))
        self._call("up")

    def stop(self, profiles=()) -> None:
        self.profiles.append(("stop", tuple(profiles)))
        self._call("stop")

    def stop_service(self, name: str) -> None:
        self.profiles.append(("stop_service", (name,)))
        self._call("stop_service")

    def run_pull(self, model: str) -> None:
        self.check(("ollama-pull",))
        self.profiles.append(("run_pull", (model,)))
        self.runs.append(("ollama-pull", model))
        self._call("run_pull")

    def down(self) -> None:
        self._call("down")

    def ps(self) -> list[dict]:
        self._call("ps")
        return list(self.ps_answer)


class FakeRegistry:
    """ghcr.io's anonymous token and manifest endpoints for one repository: its tag answers with an OCI index holding
    an amd64 entry, an arm64 entry and a build attestation, and each platform manifest answers by its digest. Other
    steward-money repositories named in `tags` list those tags (in pages of `page_size`, with a Link to the next) and
    answer each with an index of their own over the same platforms. Tests change what is served (`served`,
    `digest_headers`, `replace_platform`, `answer_with`, `tags`) and read back every request."""

    TOKEN = "anonymous-pull-token"
    INDEX_TYPE = "application/vnd.oci.image.index.v1+json"
    LIST_TYPE = "application/vnd.docker.distribution.manifest.list.v2+json"
    MANIFEST_TYPE = "application/vnd.oci.image.manifest.v1+json"
    # Each platform's config size, then its layer sizes.
    SIZES = {"amd64": (1000, (150_000_000, 40_000_000, 2_500)), "arm64": (1200, (140_000_000, 38_000_000, 2_400))}

    def __init__(self, repo: str = "steward-money/steward", tag: str = "0.2.0") -> None:
        self.repo, self.tag = repo, tag
        self.served: dict[str, tuple[bytes, str]] = {}       # a tag or digest -> (its bytes, its media type)
        self.digest_headers: dict[str, str | None] = {}      # a reference -> its Docker-Content-Digest (None: none)
        self.platform_digest: dict[str, str] = {}
        self.size_bytes: dict[str, int] = {}
        entries = []
        for arch, (config, layers) in self.SIZES.items():
            body = json.dumps({
                "schemaVersion": 2, "mediaType": self.MANIFEST_TYPE,
                "config": {"mediaType": "application/vnd.oci.image.config.v1+json", "size": config,
                           "digest": self.sha(f"{arch} config".encode())},
                "layers": [{"mediaType": "application/vnd.oci.image.layer.v1.tar+gzip", "size": size,
                            "digest": self.sha(f"{arch} layer {i}".encode())} for i, size in enumerate(layers)],
            }).encode()
            digest = self.sha(body)
            self.served[digest] = (body, self.MANIFEST_TYPE)
            self.platform_digest[arch] = digest
            self.size_bytes[arch] = config + sum(layers)
            entries.append({"mediaType": self.MANIFEST_TYPE, "digest": digest, "size": len(body),
                            "platform": {"architecture": arch, "os": "linux"} | ({"variant": "v8"} if arch == "arm64"
                                                                                  else {})})
        entries.append({"mediaType": self.MANIFEST_TYPE, "digest": self.sha(b"attestation"), "size": 840,
                        "platform": {"architecture": "unknown", "os": "unknown"},
                        "annotations": {"vnd.docker.reference.type": "attestation-manifest"}})
        self.served[tag] = (json.dumps({"schemaVersion": 2, "mediaType": self.INDEX_TYPE,
                                        "manifests": entries}).encode(), self.INDEX_TYPE)
        # Another steward-money repository's name ("steward-manager") -> its tags, listed at /v2/<repo>/tags/list. Each
        # of them answers with an index of its own (index_digest), holding the same platform manifests.
        self.tags: dict[str, list[str]] = {}
        self.page_size: int | None = None                   # tags per page of the list; None: all on one
        self.requests: list[httpx2.Request] = []
        self._answers: list[tuple[str, int, dict, bytes]] = []
        self.transport = httpx2.MockTransport(self)

    @staticmethod
    def sha(body: bytes) -> str:
        return "sha256:" + hashlib.sha256(body).hexdigest()

    def _index_of(self, name: str, tag: str) -> bytes:
        """The index another repository's tag answers with: the release's own, named for that repository and tag."""
        index = json.loads(self.served[self.tag][0])
        index["annotations"] = {"org.opencontainers.image.ref.name": f"{name}:{tag}"}
        return json.dumps(index).encode()

    def index_digest(self, name: str, tag: str) -> str:
        """The digest steward-money/<name>:<tag> resolves to."""
        return self.sha(self._index_of(name, tag))

    def _tag_list(self, name: str, request: httpx2.Request) -> httpx2.Response:
        tags = self.tags.get(name) or [self.tag]     # the release's own repository lists its one tag
        last = request.url.params.get("last")
        start = tags.index(last) + 1 if last in tags else 0
        size = min(int(request.url.params.get("n", "1000")), self.page_size or len(tags) or 1)
        page = tags[start:start + size]
        headers = {}
        if start + size < len(tags):
            headers["Link"] = f'</v2/steward-money/{name}/tags/list?n={size}&last={page[-1]}>; rel="next"'
        return httpx2.Response(200, json={"name": f"steward-money/{name}", "tags": page}, headers=headers)

    @property
    def digest(self) -> str:
        """The index digest: what the tag resolves to and what the release's signature covers."""
        return self.sha(self.served[self.tag][0])

    @property
    def urls(self) -> list[httpx2.URL]:
        return [r.url for r in self.requests]

    def replace_platform(self, arch: str, body: bytes) -> None:
        """Serve a new platform manifest, its digest and the index entry naming it changed to match."""
        old = self.platform_digest[arch]
        new = self.platform_digest[arch] = self.sha(body)
        del self.served[old]
        self.served[new] = (body, self.MANIFEST_TYPE)
        index, media_type = self.served[self.tag]
        self.served[self.tag] = (index.replace(old.encode(), new.encode()), media_type)

    def answer_with(self, response: httpx2.Response, on: str = "") -> None:
        """Answer every request whose path contains `on` with this response instead."""
        self._answers.append((on, response.status_code, dict(response.headers), response.content))

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        for on, status, headers, content in self._answers:
            if on in request.url.path:
                return httpx2.Response(status, headers=headers, content=content)
        if request.url.host != "ghcr.io":
            return httpx2.Response(404)
        repos = {self.repo} | {f"steward-money/{name}" for name in self.tags}
        if request.url.path == "/token":
            if dict(request.url.params) not in [{"scope": f"repository:{r}:pull", "service": "ghcr.io"} for r in repos]:
                return httpx2.Response(401, json={"errors": [{"code": "UNAUTHORIZED"}]})
            return httpx2.Response(200, json={"token": self.TOKEN})
        m = re.fullmatch(r"/v2/(steward-money/[a-z0-9-]+)/(manifests/(.+)|tags/list)", request.url.path)
        if not m or m[1] not in repos:
            return httpx2.Response(404, json={"errors": [{"code": "NAME_UNKNOWN"}]})
        if request.headers.get("authorization") != f"Bearer {self.TOKEN}":
            return httpx2.Response(401, json={"errors": [{"code": "UNAUTHORIZED"}]})
        name, ref = m[1].removeprefix("steward-money/"), m[3]
        if ref is None:
            return (self._tag_list(name, request) if name in self.tags or m[1] == self.repo
                    else httpx2.Response(404))
        if ref in self.tags.get(name, []) and not (m[1] == self.repo and ref == self.tag):
            body = self._index_of(name, ref)
            return httpx2.Response(200, content=body, headers={"Content-Type": self.INDEX_TYPE,
                                                               "Docker-Content-Digest": self.sha(body)})
        if ref not in self.served or (m[1] != self.repo and ref == self.tag):
            return httpx2.Response(404, json={"errors": [{"code": "MANIFEST_UNKNOWN"}]})
        body, media_type = self.served[ref]
        header = self.digest_headers.get(ref, self.sha(body))
        return httpx2.Response(200, content=body, headers={"Content-Type": media_type}
                               | ({"Docker-Content-Digest": header} if header else {}))


TIMED_OUT = "cosign didn't finish checking the signature"      # verify.verify's words when cosign ran out of time


def fake_verify(ok: bool, *, timed_out: bool = False):
    """A stand-in for verify.verify: records each (image, digest, tag) in `.calls`, and raises NotSigned unless ok.
    With `timed_out` it fails as a cosign that never finished does: verify.TimedOut, in verify's words for that."""
    from steward_manager.verify import TimedOut
    calls: list[tuple[str, str, str]] = []

    def check(image: str, digest: str, tag: str) -> None:
        calls.append((image, digest, tag))
        if timed_out:
            raise TimedOut(TIMED_OUT)
        if not ok:
            raise NotSigned("the signature didn't check out")

    check.calls = calls
    return check


@pytest.fixture
def fake_docker() -> FakeDocker:
    return FakeDocker()


@pytest.fixture
def fake_raw_docker():
    d = FakeRawDocker()
    yield d
    d.close()


@pytest.fixture
def fake_compose() -> FakeCompose:
    return FakeCompose()


@pytest.fixture
def fake_registry() -> FakeRegistry:
    return FakeRegistry()


class FakeClock:
    """A monotonic clock that moves only when slept on, so a three-minute wait runs in no time."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


STEWARD_ID = "5" * 64                                  # the container compose makes for Steward, in the world
STEWARD_IMAGE_ID = "sha256:" + "6" * 64                # its image's local ID, as the container list gives it
STEWARD_LOG = b"INFO starting Steward\nINFO the books opened\n"


class World:
    """The manager's whole world on the fakes: Docker, ghcr.io, compose and the cosign check, its state folder, a
    clock that moves only when slept on, `Deps` built on all of them, a TestClient on its app, and same-origin write
    headers. `calls` lists, in order, the steps a start takes: resolve, pull, verify, write_project, write_install, up,
    health and stop. A compose `up` that succeeds makes Steward's container and data volume, labelled as the
    manager's. Shared by the manager's tests and web/e2e/manager_server.py."""

    TOKEN = "w" * 43
    HOST = "127.0.0.1:8425"

    def __init__(self, root) -> None:
        from datetime import datetime, timezone
        from pathlib import Path

        from steward_manager.engine import Engine
        from steward_manager.registry import Registry
        from steward_manager.server import Deps

        self.calls: list[str] = []
        self.docker = FakeRawDocker()         # it also speaks the hijacked exec, for an exec with input
        self.registry = FakeRegistry()
        self.compose = _WorldCompose(self)
        self.verify_ok = True
        self.offline = False                  # ghcr.io can't be reached
        self.docker_down = False              # nothing answers on Docker's socket
        self.verified: list[tuple[str, str, str]] = []
        self.clock = FakeClock()
        self.sleep = self.clock.sleep
        self.state = Path(root) / "state"
        dist = Path(root) / "dist-manager"
        (dist / "assets").mkdir(parents=True, exist_ok=True)
        (dist / "manager.html").write_bytes(b"<!doctype html><title>Steward setup</title>")
        docker, registry = self.docker, self.registry

        def to_docker(request: httpx2.Request) -> httpx2.Response:
            if self.docker_down:
                raise httpx2.ConnectError("no socket", request=request)
            self._note_docker(request)
            return docker(request)

        def to_registry(request: httpx2.Request) -> httpx2.Response:
            self._note_registry(request)
            if self.offline:
                raise httpx2.ConnectError("no network", request=request)
            return registry(request)

        def connect():
            if self.docker_down:
                raise ConnectionRefusedError("no socket")
            return docker.connect()

        self.deps = Deps(engine=Engine(transport=httpx2.MockTransport(to_docker), connect=connect),
                         compose=self.compose,
                         registry=Registry(transport=httpx2.MockTransport(to_registry)), verify=self._verify,
                         state_dir=self.state, shipped_dir=Path(__file__).resolve().parents[1] / "deploy",
                         dist_dir=dist, token=self.TOKEN, release_tag="v0.2.0",
                         now=lambda: datetime(2026, 11, 25, 9, 30, tzinfo=timezone.utc),
                         compose_at=lambda folder: _FolderCompose(self, folder))
        self.config_edit = None               # changes `config` makes to a project's config, as a release might
        self.write_headers = {"X-Steward-Setup-Token": self.TOKEN, "Origin": f"http://{self.HOST}"}
        self._client = None

    @property
    def client(self):
        """A TestClient on the manager's app, sending the token on every request. Made on first use, so a test can
        change `deps` before it."""
        if self._client is None:
            from fastapi.testclient import TestClient

            from steward_manager.server import create_app
            self._client = TestClient(create_app(self.deps), base_url=f"http://{self.HOST}",
                                      headers={"X-Steward-Setup-Token": self.TOKEN}, raise_server_exceptions=False)
        return self._client

    # The world, as tests set it

    @property
    def digest(self) -> str:
        """The digest ghcr.io resolves Steward's release to: what is pulled, checked and pinned."""
        return self.registry.digest

    def manager_digest(self, version: str) -> str:
        """The digest ghcr.io resolves the steward-manager image of `version` to (offered in registry.tags)."""
        return self.registry.index_digest("steward-manager", version)

    @property
    def now(self):
        """The time on the world's clock, as `deps.now()` gives it."""
        return self.deps.now()

    def keep_update(self, version: str, manager_digest: str) -> None:
        """The update check's kept answer, as a check just now that found and verified `version` leaves it."""
        from steward_manager import updates
        updates._keep(self.state, self.now, updates._notice(version, manager_digest))

    @property
    def exec_answers(self) -> dict:
        return self.docker.exec_answers

    @property
    def compose_runs(self) -> list[tuple[str, str]]:
        """Each one-shot compose `run`, as (service, model)."""
        return self.compose.runs

    @property
    def removed_images(self) -> list[str]:
        return self.docker.removed_images

    def state_text(self) -> str:
        """Every file in the manager's state folder, as text."""
        return "".join(f.read_bytes().decode("utf-8", "replace") for f in sorted(self.state.rglob("*")) if f.is_file())

    def leave_volume(self, name: str, *, project: str) -> None:
        """A volume an earlier `compose up` left behind, as compose labels it."""
        if not any(v["Name"] == name for v in self.docker.volumes):
            self.docker.add_volume(name, {"com.docker.compose.project": project,
                                          "com.docker.compose.volume": name.removeprefix(f"{project}_")})

    def hand_install(self) -> None:
        """deploy/compose.yml run by hand: Steward's project with no manager label, and its data volume."""
        self.docker.add_container("a" * 64, "ghcr.io/steward-money/steward:0.1.2", names=("steward-steward-1",),
                                  labels={"com.docker.compose.project": "steward",
                                          "com.docker.compose.service": "steward"})
        self.leave_volume("steward_steward-data", project="steward")

    def record_writes(self, monkeypatch) -> None:
        """Note write_project and write_install in `calls` as the starter makes them."""
        from steward_manager import start

        for name in ("write_project", "write_install"):
            real = getattr(start, name)

            def noted(*args, _real=real, _name=name, **kw):
                self.note(_name)
                return _real(*args, **kw)
            monkeypatch.setattr(start, name, noted)

    # Behind the fakes

    def note(self, call: str) -> None:
        self.calls.append(call)

    def _verify(self, image: str, digest: str, tag: str) -> None:
        self.note(self._verify_call(image, tag))
        self.verified.append((image, digest, tag))
        if not self.verify_ok:
            raise NotSigned("the signature didn't check out")

    def _verify_call(self, image: str, tag: str) -> str:
        return "verify"

    def _note_registry(self, request: httpx2.Request) -> None:
        if request.url.path == "/token":
            self.note("resolve")

    def _note_docker(self, request: httpx2.Request) -> None:
        path = request.url.path.removeprefix(API)
        if (request.method, path) == ("POST", "/images/create"):
            self.note("pull")
        elif request.method == "POST" and re.fullmatch(r"/containers/[^/]+/exec", path):
            if json.loads(request.content).get("Cmd") == list(ExecCmd.HEALTH.value):
                self.note("health")

    def _profiles_on(self, profiles=()) -> set[str]:
        """The profiles a compose verb runs with: those it names, and those COMPOSE_PROFILES gives from the record."""
        from steward_manager.project import profiles as record_profiles
        from steward_manager.project import read_install
        return set(profiles) | set(record_profiles(read_install(self.state)))

    def steward_up(self, profiles=()) -> None:
        """Steward's container running, as the manager's `compose up` leaves it, with a short log; and the gateway, and
        Ollama on its card, when the profiles named or COMPOSE_PROFILES turn them on."""
        from steward_manager.project import LABEL
        labels = {"com.docker.compose.project": "steward", "com.docker.compose.service": "steward", LABEL: "1"}
        mounts = ({"Type": "volume", "Name": "steward_steward-data", "Source": "", "Destination": "/data"},)
        self.docker.containers = [c for c in self.docker.containers if c["Id"] != STEWARD_ID]
        self.docker.add_container(STEWARD_ID, f"ghcr.io/steward-money/steward@{self.digest}",
                                  names=("steward-steward-1",), labels=labels, mounts=mounts,
                                  image_id=STEWARD_IMAGE_ID, status="Up 2 minutes (healthy)")
        self.docker.container_logs[STEWARD_ID] = multiplexed(STEWARD_LOG)
        self.leave_volume("steward_steward-data", project="steward")
        on = self._profiles_on(profiles)
        if "gateway" in on:
            self.docker.add_gateway()
        if "ollama-nvidia" in on:
            self.docker.add_ollama()

    def _steward_stopped(self, profiles=()) -> None:
        on = self._profiles_on(profiles)
        stopped = {STEWARD_ID, *((GATEWAY_ID,) if "gateway" in on else ()),
                   *((OLLAMA_ID,) if "ollama-nvidia" in on else ())}
        for c in self.docker.containers:
            if c["Id"] in stopped:
                c["State"] = "exited"

    def _service_stopped(self, services=()) -> None:
        """Compose's `stop <service>`: that service's containers stop; nothing is removed."""
        for c in self.docker.containers:
            if c["Labels"].get("com.docker.compose.service") in services:
                c["State"] = "exited"


class _WorldCompose(FakeCompose):
    """FakeCompose in the world: each verb goes into the world's `calls`, and `up` and `stop` change Docker, touching
    a service behind a profile only when that profile is named, as compose does. `record_profiles` keeps, for each
    `up` and `stop`, the COMPOSE_PROFILES the manager's Compose would run it with: the install record's as it is then
    (`project.profiles`, which server.serve() hands every Compose it makes). `check` reads the install's project as
    it is written then, with only the services that would run, and refuses it as Compose does when it asks Docker for
    a path only the manager has; before there is a project it reads nothing."""

    def __init__(self, world: World) -> None:
        super().__init__()
        self._world = world
        self.record_profiles: list[tuple[str, str]] = []

    def check(self, profiles=()) -> None:
        super().check(profiles)
        folder = self._world.state / "steward"
        if (folder / "compose.manager.yml").is_file() and manager_only(_resolved(self._world, folder, profiles),
                                                                       str(folder)):
            raise ComposeError(MANAGER_ONLY)

    def _call(self, verb: str) -> None:
        from steward_manager.project import profiles, read_install
        if verb in ("up", "stop"):
            self.record_profiles.append((verb, ",".join(profiles(read_install(self._world.state)))))
        self._world.note(verb)
        super()._call(verb)
        named = self.profiles[-1][1] if verb in ("up", "stop", "stop_service", "run_pull") and self.profiles else ()
        if verb == "up":
            self._world.steward_up(named)
        elif verb in ("stop", "down"):
            self._world._steward_stopped(named)
        elif verb == "stop_service":
            self._world._service_stopped(named)
        elif verb == "run_pull":
            self._world.docker.add_pull(*named)


class _FolderCompose(FakeCompose):
    """Compose on another project folder of the world's (the update's steward.next): `config` is what compose gives for
    the files there, with the world's `config_edit` applied, as a release's own compose.yml might change it. `check`
    reads the same project with only the services that would run (the sidecar only while the record turns phone access
    on) and refuses it as Compose does, when it asks Docker for a path only the manager has."""

    def __init__(self, world: World, folder) -> None:
        super().__init__()
        self._world = world
        self._folder = folder

    def _call(self, verb: str) -> None:
        self._world.note(verb)
        super()._call(verb)

    def _config(self) -> dict:
        config = project_config(self._folder)
        if self._world.config_edit is not None:
            self._world.config_edit(config)
        return config

    def config(self) -> dict:
        self._call("config")
        return self._config()

    def resolved(self, profiles=()) -> dict:
        return _resolved(self._world, self._folder, profiles, self._config())

    def check(self, profiles=()) -> None:
        super().check(profiles)
        if manager_only(self.resolved(profiles), str(self._folder)):
            raise ComposeError(MANAGER_ONLY)


def _resolved(world: World, folder, profiles=(), config: dict | None = None) -> dict:
    """The project in `folder` with only the services that would run: the sidecar only while the record or `profiles`
    turns phone access on."""
    from steward_manager.project import profiles as record_profiles, read_install
    config = project_config(folder) if config is None else config
    if "tailscale" not in (*profiles, *record_profiles(read_install(world.state))):
        del config["services"]["tailscale"]
    return config


def write_old_override(world: World) -> None:
    """The install's override as a manager from before the inline serve config wrote it with phone access on: the
    sidecar gets the manager's label and nothing else, so compose.yml's bind of the project's serve.json stands."""
    path = world.state / "steward" / "compose.manager.yml"
    services = {name: {k: v for k, v in svc.items() if name != "tailscale" or k == "labels"}
                for name, svc in read_override(path)["services"].items()}
    assert set(services["tailscale"]) == {"labels"}
    path.write_text(json.dumps({"services": services}, indent=2) + "\n")


def project_config(folder) -> dict:
    """What `docker compose config --format json` gives, every profile on, for a project the manager wrote from the
    shipped compose.yml: Steward published on 127.0.0.1:8420 alone with its books in the steward-data volume, the
    override's images and binds, and the sidecar as compose.yml has it, serve.json bound from the project folder,
    unless the override gives it its volumes again without that bind and its serve config inline."""
    whole = read_override(folder / "compose.manager.yml")
    override = whole["services"]
    services = {}
    for name, svc in override.items():
        if name == "tailscale":
            continue                      # phone access labels compose.yml's sidecar; it is laid over it below
        if "image" not in svc:            # Ask labels compose.yml's ollama-gpu and ollama-pull, on its own pin
            svc = svc | {"image": OLLAMA_IMAGE}
        binds = [{"type": "bind", "source": v["source"].replace("$$", "$"), "target": v["target"],
                  **({"read_only": True} if v.get("read_only") else {})} for v in svc.get("volumes", [])]
        services[name] = {"image": svc["image"], "labels": svc.get("labels", {}), "volumes": binds}
    steward = services["steward"]
    steward["ports"] = [{"mode": "ingress", "host_ip": "127.0.0.1", "target": 8420, "published": "8420",
                         "protocol": "tcp"}]
    steward["volumes"] = [{"type": "volume", "source": "steward-data", "target": "/data", "volume": {}},
                          *steward["volumes"]]
    sidecar = override.get("tailscale", {})
    kept = [{"type": "volume", "source": "tailscale-state", "target": "/var/lib/tailscale", "volume": {}}]
    assert sidecar.get("volumes", ["tailscale-state:/var/lib/tailscale"]) == ["tailscale-state:/var/lib/tailscale"]
    if "volumes" not in sidecar:
        kept.append({"type": "bind", "source": str(folder / "tailscale" / "serve.json"), "target": "/config/serve.json"})
    services["tailscale"] = {"image": "tailscale/tailscale:v1.104.1@" + TAILSCALE_DIGEST,
                             "labels": sidecar.get("labels", {}), "volumes": kept,
                             **({"configs": sidecar["configs"]} if "configs" in sidecar else {})}
    return {"name": "steward", "services": services,
            "volumes": {"steward-data": {"name": "steward_steward-data"},
                        "tailscale-state": {"name": "steward_tailscale-state"}},
            **({"configs": whole["configs"]} if "configs" in whole else {})}


def offer_release(world: World, version: str, *, tailscale_digest: str | None = None,
                  ollama_digest: str | None = None) -> None:
    """ghcr.io offering release `version` of the manager and every release image beside 0.2.0, the manager's image
    holding the shipped compose.yml (its Tailscale sidecar pinned to `tailscale_digest` when given) and serve.json,
    and runner answers for a backup and a restore."""
    from pathlib import Path

    for name in ("steward-manager", "steward", "steward-gateway", "steward-proxy"):
        tags = world.registry.tags.setdefault(name, ["0.2.0"])
        if version not in tags:
            tags.append(version)
    deploy = Path(__file__).resolve().parents[1] / "deploy"
    compose_yml = (deploy / "compose.yml").read_bytes()
    if tailscale_digest is not None:
        assert compose_yml.count(TAILSCALE_DIGEST.encode()) == 1
        compose_yml = compose_yml.replace(TAILSCALE_DIGEST.encode(), tailscale_digest.encode())
    if ollama_digest is not None:
        old = OLLAMA_IMAGE.split("@")[1].encode()
        assert compose_yml.count(old) == 1
        compose_yml = compose_yml.replace(old, ollama_digest.encode())
    world.docker.archive = tar_of("project", [("compose.yml", compose_yml),
                                              ("tailscale/serve.json", (deploy / "tailscale/serve.json").read_bytes())])
    world.docker.run_answers.setdefault(ExecCmd.BACKUP, (0, b"/data/backups/steward-directory-20261125-093000.db\n"))
    world.docker.run_answers.setdefault(ExecCmd.RESTORE, (0, json.dumps(
        {"restored": "stamp:20261125-093000", "kept": "20261125-094000", "books": 1, "files": 0,
         "files_missing": 0}) + "\n"))


class Crash(BaseException):
    """The window closed, Docker restarted or the laptop slept: not an Exception, so nothing in the manager catches
    it, and the update stops where it was."""


@dataclass(frozen=True)
class RunnerCall:
    cmd: str
    image: str             # "old" or "new": the release whose Steward image it ran
    env: dict
    volumes_from: str


NEW_VERSION = "0.3.0"
NEW_STEWARD_ID = "8" * 64                              # the container compose makes for the new release's Steward
NEW_IMAGE_ID = "sha256:" + "7" * 64
_UPDATE_REAL: dict = {}


class UpdateWorld(World):
    """The world with the manager's own install of 0.2.0 running and healthy, for the update. `calls` names each step
    the update takes ("resolve:steward", "verify:steward:v0.3.0", "pull:steward", "read_files", "config", "stop",
    "run_once:BACKUP:old", "switch", "up", "healthy", ...); `effects` lists every side effect in order, journal and
    project writes included, and crash_on_side_effect(n) raises Crash at the n-th of them. Compose `up` starts the
    release the project folder pins; the new Steward answers its health check as `new_steward_healthy` says. A backup
    runner answers with a new stamp's directory and book copies; a restore runner restores (or refuses, for an image
    in `restore_fails`)."""

    def __init__(self, root) -> None:
        super().__init__(root)
        self.effects: list[str] = []
        self._crash_at: int | None = None
        self.new_steward_healthy = True
        self.old_steward_healthy = True
        self.old_comes_back = True            # the old Steward answers again after a rollback
        self.restore_fails: set[str] = set()  # "new", "old": the images whose restore refuses
        self.backup_answer: tuple | None = None   # what a backup runner answers instead of a new stamp
        self.keep_answer: tuple | None = None     # what a keep runner answers instead of a new kept set
        self.new_started = False
        self.restored = False
        self.kept_sets: list[dict] = []           # each restore's kept set, newest first, as `steward backups` lists
        self.stamps: list[tuple[int, str]] = []   # (how many calls there were when it was made, the stamp)
        self._runs: dict[str, tuple] = {}
        self.docker.exec_hook = self._exec_answer
        self.docker.run_hook = self._run_answer
        self.install_own()

    def install_own(self) -> None:
        """The manager's own install of 0.2.0, running (also what web/e2e/manager_server.py puts back between tests)."""
        from steward_manager.project import Install, write_install, write_project

        made = "2026-11-25T09:00:00Z"
        write_project(self.state, self.deps.shipped_dir, "v0.2.0", self.old_digest)
        write_install(self.state, Install("v0.2.0", self.old_digest, made, made))
        self.steward_up()

    # The world, as tests set it

    @property
    def old_digest(self) -> str:
        return self.digest

    @property
    def new_digest(self) -> str:
        return self.registry.index_digest("steward", NEW_VERSION)

    def offer(self, version: str = NEW_VERSION, *, tailscale_digest: str | None = None,
              ollama_digest: str | None = None) -> None:
        """Release `version` on ghcr.io, found and kept by the update check, as the window's notice has it. Its
        compose.yml pins the Tailscale sidecar to `tailscale_digest` when given, else as the shipped one does."""
        from steward_manager import updates

        offer_release(self, version, tailscale_digest=tailscale_digest, ollama_digest=ollama_digest)
        assert updates.check(self.deps, now=self.deps.now()) is not None
        self.calls.clear()
        self.effects.clear()
        self.verified.clear()

    def run_gateway(self) -> None:
        """The gateway started beside Steward, as `compose --profile gateway up` does."""
        self.steward_up(("gateway",))

    def phone_on(self, address: str = "https://steward.tail1234.ts.net") -> None:
        """Phone access on, as the manager leaves it: the record's phone setting, the project written with it (the
        sidecar labelled as the manager's, Steward's address in .env) and the sidecar running on the project's pin."""
        from dataclasses import replace

        from steward_manager.project import PhoneSetting, read_install, write_install, write_project

        install = read_install(self.state)
        phone = PhoneSetting(address, "2026-11-25T09:10:00Z")
        write_project(self.state, self.deps.shipped_dir, install.release_tag, install.steward_digest, phone=phone)
        write_install(self.state, replace(install, phone=phone))
        self.steward_up()

    def ask_on(self, ollama: str | None = None, *, on: bool = True) -> None:
        """Ask as the manager leaves it: the record's Ask setting and the gateway's pin (the 0.2.0 gateway), the project
        written with them and, with `on`, the gateway (and Ollama in Docker) running. `on` false: Ask turned off, which
        keeps the gateway's pin in the record's others, as turning off does."""
        from dataclasses import replace

        from steward_manager.project import AskSetting, read_install, write_install, write_project

        install = read_install(self.state)
        ask = AskSetting(on, ollama, "2026-11-25T09:20:00Z")
        others = {"gateway": self.registry.index_digest("steward-gateway", "0.2.0")}
        write_project(self.state, self.deps.shipped_dir, install.release_tag, install.steward_digest,
                      others=others if on else {}, ask=ask)
        write_install(self.state, replace(install, others=others, ask=ask))
        self.steward_up(("gateway",) if on else ())

    def ollama(self) -> dict | None:
        return next((c for c in self.docker.containers if c["Id"] == OLLAMA_ID), None)

    def gateway(self) -> dict | None:
        return next((c for c in self.docker.containers if c["Id"] == GATEWAY_ID), None)

    def crash_on_side_effect(self, n: int) -> None:
        self._crash_at = n

    def stop_crashing(self) -> None:
        self._crash_at = None

    def record_update(self, monkeypatch) -> None:
        """Note the update's own writes and folder moves as side effects: the journal, the next project, the record,
        the switch and the switch back, and removing a folder."""
        from steward_manager import update

        def effect_of(name, real):
            def noted(*args, **kw):
                if name == "write_journal":
                    self.effect(f"journal:{args[1].phase}")
                elif name in ("_switch", "_switch_back"):
                    self.note(name.removeprefix("_"))
                else:
                    self.effect(name)
                return real(*args, **kw)
            return noted

        from steward_manager import runs
        for name in ("write_journal", "write_project", "write_install", "_switch", "_switch_back", "_remove"):
            module = runs if name == "write_install" else update      # the record is written through runs.py
            real = _UPDATE_REAL.setdefault(name, getattr(module, name))
            monkeypatch.setattr(module, name, effect_of(name, real))

    # What happened

    def journal(self) -> dict:
        return json.loads((self.state / "update.json").read_text())

    def env_text(self) -> str:
        return (self.state / "steward" / ".env").read_text()

    def compose_profiles(self) -> str:
        """COMPOSE_PROFILES on the last `up`, as the manager's Compose would run it."""
        return next(p for verb, p in reversed(self.compose.record_profiles) if verb == "up")

    def sidecar(self) -> dict | None:
        return next((c for c in self.docker.containers if c["Id"] == TAILSCALE_ID), None)

    def project_digest(self) -> str:
        """The digest the project in /state/steward pins Steward to."""
        override = read_override(self.state / "steward" / "compose.manager.yml")
        return override["services"]["steward"]["image"].split("@", 1)[1]

    def runner_calls(self, cmd: str) -> list[RunnerCall]:
        want = list(ExecCmd[cmd].value)
        return [RunnerCall(cmd, self._which(b["Image"]), dict(e.split("=", 1) for e in b.get("Env", [])),
                           b["HostConfig"]["VolumesFrom"][0].split(":")[0])
                for b in self.docker.created_bodies.values() if b.get("Cmd") == want]

    def stamp_made_after(self, call: str) -> str:
        after = self.calls.index(call)
        return next(stamp for n, stamp in self.stamps if n > after)

    def restored_iff_new_started(self) -> bool:
        return self.restored == self.new_started

    # Behind the fakes

    def effect(self, name: str) -> None:
        if self._crash_at is not None and len(self.effects) == self._crash_at:
            raise Crash(name)
        self.effects.append(name)

    def note(self, call: str) -> None:
        if call == "ps":            # a read, in no particular place
            return
        self.effect(call)
        self.calls.append(call)

    def _verify_call(self, image: str, tag: str) -> str:
        return f"verify:{image.rsplit('/', 1)[1]}:{tag}"

    def _note_registry(self, request: httpx2.Request) -> None:
        if request.url.path == "/token":
            repo = request.url.params["scope"].split(":")[1]
            self.note(f"resolve:{repo.rsplit('/', 1)[1]}")

    def _note_docker(self, request: httpx2.Request) -> None:
        method, path = request.method, request.url.path.removeprefix(API)
        if (method, path) == ("POST", "/images/create"):
            ref = request.url.params["fromImage"]
            # Tailscale's image isn't one of the release's: its pull is named by the whole pin.
            self.note(f"pull:{ref if ref.startswith(('tailscale/', 'ollama/')) else ref.split('@')[0].rsplit('/', 1)[1]}")
        elif method == "DELETE" and path.startswith("/images/"):
            self.note(f"remove_image:{path.split('@')[0].rsplit('/', 1)[1]}")
        elif method == "POST" and re.fullmatch(r"/containers/[^/]+/exec", path):
            cmd = json.loads(request.content).get("Cmd")
            if cmd == list(ExecCmd.HEALTH.value):
                self.note("healthy")
            elif cmd == list(ExecCmd.REMOVE_KEPT.value):
                self.effect("exec:REMOVE_KEPT")       # it deletes the update's copy: a cut can fall just before it
        elif (method, path) == ("POST", "/containers/create"):
            body = json.loads(request.content)
            cmd = next((c for c in ExecCmd if list(c.value) == body.get("Cmd")), None)
            if cmd is not None:
                self.note(f"run_once:{cmd.name}:{self._which(body['Image'])}")
        elif method == "GET" and re.fullmatch(r"/containers/[^/]+/archive", path):
            self.note("read_files")

    def _which(self, image: str) -> str:
        if image == STEWARD_IMAGE_ID or image.endswith("@" + self.old_digest):
            return "old"
        if image == NEW_IMAGE_ID or image.endswith("@" + self.new_digest):
            return "new"
        return "other"

    def steward_up(self, profiles=()) -> None:
        """Compose's `up`: Steward recreated from the release the project pins, and the gateway too when its profile
        ("gateway") is named. Without it, as with compose, a gateway container is left as it was, on its old image.
        While the record turns phone access on, the sidecar runs, recreated when the project pins another image."""
        from steward_manager.project import LABEL
        digest = self.project_digest()
        new = digest == self.new_digest
        self.new_started = self.new_started or new
        override = read_override(self.state / "steward" / "compose.manager.yml")["services"]
        labels = {"com.docker.compose.project": "steward", LABEL: "1"}
        mounts = [{"Type": "volume", "Name": "steward_steward-data", "Source": "", "Destination": "/data"}]
        mounts += [{"Type": "bind", "Source": v["source"].replace("$$", "$"), "Destination": v["target"]}
                   for v in override["steward"].get("volumes", [])]
        on = self._profiles_on(profiles)
        recreated = (STEWARD_ID, NEW_STEWARD_ID, *((GATEWAY_ID,) if "gateway" in on else ()))
        self.docker.containers = [c for c in self.docker.containers if c["Id"] not in recreated]
        self.docker.add_container(NEW_STEWARD_ID if new else STEWARD_ID, f"ghcr.io/steward-money/steward@{digest}",
                                  names=("steward-steward-1",), mounts=tuple(mounts),
                                  labels=labels | {"com.docker.compose.service": "steward"},
                                  image_id=NEW_IMAGE_ID if new else STEWARD_IMAGE_ID, status="Up 2 seconds")
        if "gateway" in on:
            gateway = override.get("gateway", {}).get("image", "ghcr.io/steward-money/steward-gateway:0.2.0")
            self.docker.add_container(GATEWAY_ID, gateway, names=("steward-gateway-1",),
                                      labels=labels | {"com.docker.compose.service": "gateway"})
        if "ollama-nvidia" in on:
            from steward_manager.project import pinned_ollama
            image = "@".join(pinned_ollama(self.state / "steward" / "compose.yml"))
            if self.ollama() is None or self.ollama()["Image"] != image:
                self.docker.containers = [c for c in self.docker.containers if c["Id"] != OLLAMA_ID]
                self.docker.add_container(OLLAMA_ID, image, names=("steward-ollama-gpu-1",),
                                          labels=labels | {"com.docker.compose.service": "ollama-gpu"})
            self.ollama()["State"] = "running"
        if self._phone_on():
            from steward_manager.project import pinned_tailscale
            image = "@".join(pinned_tailscale(self.state / "steward" / "compose.yml"))
            if self.sidecar() is None or self.sidecar()["Image"] != image:
                self.docker.add_sidecar()
                self.sidecar()["Image"] = image
            self.sidecar()["State"] = "running"
        self._compose_rows()
        self.leave_volume("steward_steward-data", project="steward")

    def _steward_stopped(self, profiles=()) -> None:
        """Compose's `stop`: Steward stops, the gateway only when its profile is named, and the sidecar while the
        record turns its profile on."""
        on = self._profiles_on(profiles)
        stopped = (STEWARD_ID, NEW_STEWARD_ID, *((GATEWAY_ID,) if "gateway" in on else ()),
                   *((OLLAMA_ID,) if "ollama-nvidia" in on else ()), *((TAILSCALE_ID,) if self._phone_on() else ()))
        for c in self.docker.containers:
            if c["Id"] in stopped:
                c["State"] = "exited"
        self._compose_rows()

    def _phone_on(self) -> bool:
        from steward_manager.project import read_install
        install = read_install(self.state)
        return install is not None and install.phone is not None

    def _compose_rows(self) -> None:
        """What `compose ps` answers: a row for each of the project's containers, in the state it is in."""
        services = {STEWARD_ID: "steward", NEW_STEWARD_ID: "steward", GATEWAY_ID: "gateway",
                    OLLAMA_ID: "ollama-gpu", TAILSCALE_ID: "tailscale"}
        self.compose.ps_answer = [{"Service": services[c["Id"]], "State": c["State"]}
                                  for c in self.docker.containers if c["Id"] in services]

    def _exec_answer(self, container_id: str, cmd: ExecCmd) -> tuple | None:
        if cmd is not ExecCmd.HEALTH:
            return None
        c = next((c for c in self.docker.containers if c["Id"] == container_id), None)
        if c is None or c["State"] != "running":
            return (1, b"", b"container is not running")
        old = self.old_steward_healthy if "switch" not in self.calls else self.old_comes_back
        ok = self.new_steward_healthy if c["ImageID"] == NEW_IMAGE_ID else old
        return (0, b"") if ok else (1, b"", b"Connection refused")

    def _run_answer(self, runner_id: str, cmd: ExecCmd, body: dict) -> tuple | None:
        if runner_id in self._runs:
            return self._runs[runner_id]
        image = self._which(body["Image"])
        if cmd is ExecCmd.BACKUP:
            if self.backup_answer is not None:
                answer = self.backup_answer
            else:
                stamp = f"20261125-0931{len(self.stamps):02d}"
                self.stamps.append((len(self.calls), stamp))
                answer = (0, f"/data/backups/steward-directory-{stamp}.db\n"
                             f"/data/backups/steward-household-{stamp}.db\n")
        elif cmd is ExecCmd.RESTORE:
            if image in self.restore_fails:
                answer = (1, '{"refused": "newer", "message": "That copy is from a newer Steward."}\n')
            else:
                self.restored = True
                env = dict(e.split("=", 1) for e in body.get("Env", []))
                # A night's copy (the stamp) or a kept set put back (Undo): either one is what is restored.
                tag = (f"stamp:{env['STEWARD_RESTORE_STAMP']}" if "STEWARD_RESTORE_STAMP" in env
                       else f"kept:{env['STEWARD_RESTORE_KEPT']}")
                kept_id = f"20261125-0940{len(self._runs):02d}"
                self.kept_sets = [k for k in self.kept_sets if f"kept:{k['id']}" != tag]     # put back, it goes
                self.kept_sets.insert(0, {"id": kept_id, "made_at": "2026-11-25T09:40:00+00:00", "restored": tag})
                answer = (0, json.dumps({"restored": tag, "kept": kept_id, "books": 1, "files": 0,
                                         "files_missing": 0}) + "\n")
        elif cmd is ExecCmd.KEEP:
            if self.keep_answer is not None:
                answer = self.keep_answer
            else:
                kept_id = f"20261125-0932{len(self._runs):02d}"
                self.kept_sets.insert(0, {"id": kept_id, "made_at": "2026-11-25T09:32:00+00:00", "restored": "copy"})
                answer = (0, json.dumps({"kept": kept_id}) + "\n")
        elif cmd is ExecCmd.RESTORE_RESUME:
            answer = (0, '{"restored": null}\n')
        elif cmd is ExecCmd.BACKUPS and self.kept_sets:
            answer = (0, json.dumps({"folder": None, "runs": [], "kept": self.kept_sets}) + "\n")
        else:
            return None
        self._runs[runner_id] = answer
        return answer


RESTORE_COMMANDS = ["paths", "backups", "restore", "remove-kept", "reset-password-stdin", "people-json"]
RESTORE_PATHS = {"data_dir": "/data", "key_path": "/data/steward.key", "backups_dir": "/backups"}
BACKUPS_ANSWER = {"folder": "C:\\Users\\alex\\Documents\\Steward backups",
                  "runs": [{"stamp": "20261120-030000", "made_at": "2026-11-20T03:00:00+00:00", "files": 2},
                           {"stamp": "20261119-030000", "made_at": "2026-11-19T03:00:00+00:00", "files": 2}],
                  "kept": [{"id": "20261124-101500", "made_at": "2026-11-24T10:15:00+00:00",
                            "restored": "stamp:20261118-030000"}]}


PEOPLE_ANSWER = [{"username": "alex", "display_name": "Alex", "role": "manager", "person": "Person 1"},
                 {"username": "kit", "display_name": "Kit", "role": "manager", "person": "Person 2"}]


def password_answers(world: World) -> None:
    """Steward's household, alex and kit, and a reset that takes any password."""
    world.exec_answers[ExecCmd.PEOPLE] = (0, json.dumps(PEOPLE_ANSWER) + "\n")
    world.exec_answers[ExecCmd.RESET_PASSWORD] = (0, '{"ok": true, "passkeys_removed": 1}\n')


def restore_answers(world: World) -> None:
    """Steward's image with the 3b commands: what it can do, its paths, its backups, a restore check that passes, and
    restore runners that put back a run, finish none, and remove a kept set."""
    world.exec_answers[ExecCmd.CAPABILITIES] = (0, json.dumps({"commands": RESTORE_COMMANDS}) + "\n")
    world.exec_answers[ExecCmd.PATHS] = (0, json.dumps(RESTORE_PATHS) + "\n")
    world.exec_answers[ExecCmd.BACKUPS] = (0, json.dumps(BACKUPS_ANSWER) + "\n")
    world.exec_answers[ExecCmd.RESTORE_CHECK] = (0, '{"ok": true, "books": 2}\n')
    world.exec_answers[ExecCmd.REMOVE_KEPT] = (0, '{"removed": "20261124-101500"}\n')
    world.docker.run_answers[ExecCmd.BACKUPS] = (0, json.dumps(BACKUPS_ANSWER) + "\n")
    world.docker.run_answers[ExecCmd.RESTORE] = (0, json.dumps(
        {"restored": "stamp:20261120-030000", "kept": "20261125-093000", "books": 2, "files": 1,
         "files_missing": 0}) + "\n")
    world.docker.run_answers[ExecCmd.RESTORE_RESUME] = (0, '{"restored": null}\n')


NEW_PC_STATUS = {"people": False, "state": "none", "refused": None, "folder": False, "runs": 0, "newest": None,
                 "journal": False}


def restore_new_answers(world: World, **status) -> None:
    """Steward's image with `restore-new` among its commands, and its answer to `restore-new-status --json`: a fresh
    install with nobody yet, changed by `status`."""
    world.exec_answers[ExecCmd.CAPABILITIES] = (0, json.dumps({"commands": [*RESTORE_COMMANDS, "restore-new"]}) + "\n")
    world.exec_answers[ExecCmd.RESTORE_NEW_STATUS] = (0, json.dumps(NEW_PC_STATUS | status) + "\n")


class RestoreWorld(World):
    """The world with the manager's own install running, its image holding the 3b commands (restore_answers), for a
    restore from the window. `calls` names each step: "exec:RESTORE_CHECK", "stop", "run_once:RESTORE", "start",
    "healthy"; reading what Steward can do and where its paths are is not a step. Steward answers its health check
    while it runs, unless `healthy_after_start` is False."""

    def __init__(self, root) -> None:
        from steward_manager.project import Install, write_install, write_project

        super().__init__(root)
        self.healthy_after_start = True
        made = "2026-11-25T09:00:00Z"
        write_project(self.state, self.deps.shipped_dir, "v0.2.0", self.digest)
        write_install(self.state, Install("v0.2.0", self.digest, made, made))
        self.steward_up()
        restore_answers(self)
        self.docker.exec_hook = self._exec_answer

    def stop_steward(self) -> None:
        self._steward_stopped()

    def runner_calls(self, cmd: str) -> list[RunnerCall]:
        want = list(ExecCmd[cmd].value)
        return [RunnerCall(cmd, b["Image"], dict(e.split("=", 1) for e in b.get("Env", [])),
                           b["HostConfig"]["VolumesFrom"][0].split(":")[0])
                for b in self.docker.created_bodies.values() if b.get("Cmd") == want]

    def _note_docker(self, request: httpx2.Request) -> None:
        method, path = request.method, request.url.path.removeprefix(API)
        if method == "POST" and (m := re.fullmatch(r"/containers/([^/]+)/(exec|stop|start)", path)):
            if m[2] != "exec":
                if m[1] == STEWARD_ID:
                    self.note(m[2])
                return
            cmd = next((c for c in ExecCmd if list(c.value) == json.loads(request.content).get("Cmd")), None)
            if cmd is ExecCmd.HEALTH:
                self.note("healthy")
            elif cmd not in (ExecCmd.CAPABILITIES, ExecCmd.PATHS):
                self.note(f"exec:{cmd.name if cmd else '?'}")
        elif (method, path) == ("POST", "/containers/create"):
            cmd = next((c for c in ExecCmd if list(c.value) == json.loads(request.content).get("Cmd")), None)
            if cmd is not None:
                self.note(f"run_once:{cmd.name}")

    def _exec_answer(self, container_id: str, cmd: ExecCmd) -> tuple | None:
        c = next((c for c in self.docker.containers if c["Id"] == container_id), None)
        if c is None or c["State"] != "running":
            return (1, b"", b"container is not running")
        if cmd is ExecCmd.HEALTH and not self.healthy_after_start and "start" in self.calls:
            return (1, b"", b"Connection refused")
        return None


class PhoneWorld(World):
    """The world with the manager's own install of 0.2.0 running, for phone access. `ts_status` scripts the sidecar's
    `tailscale status --json` answers (the last one repeating) and `ts_logs` what it prints. Compose `up` starts the
    sidecar while the install record turns its profile on, and recreates Steward only when its settings changed,
    counted in `steward_recreated`. `calls` names each step: "pull:<image>", "write_project:phone" (phone access on,
    no address yet), "write_project:address", "write_project:off", "up", "stop_service", "ts_status", "logs" and
    "health"; `effects` lists the side effects among them, record writes included, and crash_on_side_effect(n) raises
    Crash at the n-th."""

    READS = frozenset({"ts_status", "logs", "health"})

    def __init__(self, root) -> None:
        from steward_manager.project import Install, write_install, write_project

        super().__init__(root)
        self.effects: list[str] = []
        self.steward_recreated = 0
        self.ts_logs: str = TAILSCALE_LOG.decode()
        self._crash_at: int | None = None
        self._steward_settings: tuple | None = None
        made = "2026-11-25T09:00:00Z"
        write_project(self.state, self.deps.shipped_dir, "v0.2.0", self.digest)
        write_install(self.state, Install("v0.2.0", self.digest, made, made))
        self.steward_up()
        self.calls.clear()

    # The world, as tests set it

    @property
    def ts_status(self) -> list:
        return self.docker.ts_status

    @ts_status.setter
    def ts_status(self, answers: list) -> None:
        self.docker.ts_status = list(answers)

    def crash_on_side_effect(self, n: int) -> None:
        self._crash_at = n

    def stop_crashing(self) -> None:
        self._crash_at = None

    def record_phone(self, monkeypatch) -> None:
        """Note phone access's writes (runs.py's, which every run's write goes through): each project write by the
        phone setting it writes, each record write as a side effect only."""
        from steward_manager import runs as phone

        real_project, real_install = phone.write_project, phone.write_install

        def project(*args, **kw):
            setting = kw.get("phone")
            self.note("write_project:" + ("off" if setting is None else "address" if setting.address else "phone"))
            return real_project(*args, **kw)

        def install(*args, **kw):
            self.effect("write_install")
            return real_install(*args, **kw)
        monkeypatch.setattr(phone, "write_project", project)
        monkeypatch.setattr(phone, "write_install", install)

    # What happened

    def existing(self):
        from steward_manager import existing
        return existing.find(self.deps.engine, self.state)

    def address_writes(self) -> int:
        return self.calls.count("write_project:address")

    def env_text(self) -> str:
        return (self.state / "steward" / ".env").read_text()

    def sidecar(self) -> dict | None:
        return next((c for c in self.docker.containers if c["Id"] == TAILSCALE_ID), None)

    # Behind the fakes

    def effect(self, name: str) -> None:
        if self._crash_at is not None and len(self.effects) == self._crash_at:
            raise Crash(name)
        self.effects.append(name)

    def note(self, call: str) -> None:
        if call == "ps":            # a read, in no particular place
            return
        if call not in self.READS:
            self.effect(call)
        self.calls.append(call)

    def _note_docker(self, request: httpx2.Request) -> None:
        method, path = request.method, request.url.path.removeprefix(API)
        if (method, path) == ("POST", "/images/create"):
            self.note(f"pull:{request.url.params['fromImage']}")
        elif method == "POST" and re.fullmatch(r"/containers/[^/]+/exec", path):
            cmd = json.loads(request.content).get("Cmd")
            if cmd == list(ExecCmd.HEALTH.value):
                self.note("health")
            elif cmd == list(ExecCmd.TS_STATUS.value):
                self.note("ts_status")
        elif method == "GET" and re.fullmatch(r"/containers/[^/]+/logs", path):
            self.note("logs")

    def _settings(self) -> tuple:
        """What Steward's container is made from: its part of the override, and .env."""
        folder = self.state / "steward"
        override = read_override(folder / "compose.manager.yml")["services"]["steward"]
        return json.dumps(override, sort_keys=True), (folder / ".env").read_text()

    def steward_up(self, profiles=()) -> None:
        """Compose's `up`: Steward recreated when its settings changed (or started when it isn't running), and the
        sidecar started while the record turns its profile on."""
        from steward_manager.project import read_install

        settings = self._settings()
        running = any(c["Id"] == STEWARD_ID and c["State"] == "running" for c in self.docker.containers)
        if settings != self._steward_settings or not running:
            if self._steward_settings is not None and settings != self._steward_settings:
                self.steward_recreated += 1
            super().steward_up(profiles)
            self._steward_settings = settings
        install = read_install(self.state)
        if install is not None and install.phone is not None:
            if self.sidecar() is None:
                self.docker.add_sidecar(log=self.ts_logs.encode())
            else:
                self.sidecar()["State"] = "running"
                self.docker.container_logs[TAILSCALE_ID] = multiplexed(self.ts_logs.encode())


class AskWorld(PhoneWorld):
    """The world with the manager's own install of 0.2.0 running, for Ask. ghcr.io offers the gateway's image of 0.2.0
    and 0.3.0. Compose `up` starts the gateway (and Ollama on its card) while the install record turns its profile on,
    and recreates Steward only when its settings changed, counted in `steward_recreated`. `calls` names each step:
    "resolve:steward-gateway:<version>", "pull:<image@digest>", "verify:steward-gateway:<tag>",
    "remove_image:<image>", "write_project:ask" (Ask on), "write_project:off", "up", "stop_service", "run_pull" and
    "health"; `effects` lists the side effects among them, record writes included, and crash_on_side_effect(n) raises
    Crash at the n-th. `gateway_recreated` counts the `up`s that remade a running gateway because its part of the
    override changed (Ollama's own app turned on or off)."""

    def __init__(self, root) -> None:
        self.gateway_recreated = 0
        self._gateway_settings: str | None = None
        super().__init__(root)
        self.registry.tags["steward-gateway"] = ["0.2.0", "0.3.0"]
        registry = self.deps.registry
        real_resolve = registry.resolve

        def resolve(image: str, tag: str, arch: str):
            self.note(f"resolve:{image.rsplit('/', 1)[1]}:{tag}")
            return real_resolve(image, tag, arch)
        registry.resolve = resolve

    @property
    def gateway_digest(self) -> str:
        """The digest ghcr.io resolves the gateway's image of 0.2.0 to: what is pulled, checked and pinned."""
        return self.registry.index_digest("steward-gateway", "0.2.0")

    def record_ask(self, monkeypatch) -> None:
        """Note Ask's writes (runs.py's, which every run's write goes through): each project write by whether it
        turns Ask on, each record write as a side effect only."""
        from steward_manager import runs as ask

        real_project, real_install = ask.write_project, ask.write_install

        def project(*args, **kw):
            setting = kw.get("ask")
            self.note("write_project:" + ("ask" if setting is not None and setting.on else "off"))
            return real_project(*args, **kw)

        def install(*args, **kw):
            self.effect("write_install")
            return real_install(*args, **kw)
        monkeypatch.setattr(ask, "write_project", project)
        monkeypatch.setattr(ask, "write_install", install)

    # What happened

    def gateway(self) -> dict | None:
        return next((c for c in self.docker.containers if c["Id"] == GATEWAY_ID), None)

    def compose_profiles(self) -> str:
        """COMPOSE_PROFILES on the last `up`, as the manager's Compose would run it."""
        return next(p for verb, p in reversed(self.compose.record_profiles) if verb == "up")

    # Behind the fakes

    def _verify_call(self, image: str, tag: str) -> str:
        return f"verify:{image.rsplit('/', 1)[1]}:{tag}"

    def _note_registry(self, request: httpx2.Request) -> None:
        pass                        # resolve() itself is noted, with the version asked for

    def _note_docker(self, request: httpx2.Request) -> None:
        method, path = request.method, request.url.path.removeprefix(API)
        if method == "DELETE" and path.startswith("/images/"):
            self.note(f"remove_image:{path.removeprefix('/images/').split('@')[0]}")
        else:
            super()._note_docker(request)

    def steward_up(self, profiles=()) -> None:
        """Compose's `up`, as PhoneWorld's, and the gateway (and Ollama on its card) started while the record turns
        its profile on: made when there is none, started again when it is stopped, else left as it is."""
        super().steward_up(profiles)
        on = self._profiles_on(profiles)
        if "gateway" in on:
            settings = json.dumps(read_override(self.state / "steward" / "compose.manager.yml")
                                  ["services"].get("gateway"), sort_keys=True)
            if self._gateway_settings is not None and settings != self._gateway_settings and self.gateway():
                self.gateway_recreated += 1
            self._gateway_settings = settings
        from steward_manager.project import read_install
        install = read_install(self.state)
        pin = install.others.get("gateway") if install is not None else None
        pinned = f"ghcr.io/steward-money/steward-gateway@{pin}" if pin else GATEWAY_IMAGE

        def add_gateway() -> None:
            self.docker.add_gateway(image=pinned)
        for service, add, id in (("gateway", add_gateway, GATEWAY_ID),
                                 ("ollama-nvidia", self.docker.add_ollama, OLLAMA_ID)):
            if service not in on:
                continue
            c = next((c for c in self.docker.containers if c["Id"] == id), None)
            if c is None:
                add()
            elif service == "gateway" and c["Image"] != pinned:       # compose makes it again from the new pin
                add()
            elif c["State"] != "running":
                c["State"], c["Status"] = "running", _HEALTH["healthy"] if service == "gateway" else "Up 2 seconds"


def run_every_flow(world: World) -> None:
    """Every flow the manager has, once each, on the world: the start, the machine check, the screens' reads and the
    target the 3b flows act on. Each later flow adds itself here as it lands, so a test over every request the manager
    sends (it never inspects a container) covers it."""
    from steward_manager import adopt, notice, targets, updates
    from steward_manager.ask import Ask
    from steward_manager.check import Checker
    from steward_manager.models import Models
    from steward_manager.phone import Phone
    from steward_manager.restore_flow import Restorer
    from steward_manager.start import Starter
    from steward_manager.update import Updater

    Starter(world.deps, sleep=world.sleep, monotonic=world.clock).run()
    Checker(world.deps).run(None, None)
    targets.current(world.deps)
    world.registry.tags.setdefault("steward-manager", ["0.2.0", "0.3.0"])
    updates.check(world.deps, now=world.deps.now())    # before GET /api/update, which then has the answer kept
    world.exec_answers[ExecCmd.CAPABILITIES] = (0, json.dumps({"commands": ["window-notice"]}) + "\n")
    assert notice.send(world.deps)                     # the window tells its own Steward what the check found
    del world.exec_answers[ExecCmd.CAPABILITIES]
    for path in ("/api/state", "/api/progress", "/api/machine-check", "/api/steward-log", "/api/backups/folder",
                 "/api/update"):
        world.client.get(path)
    world.client.post("/api/setup-link", headers=world.write_headers)
    world.client.put("/api/backups/folder", json={"path": "/home/alex/Steward backups"}, headers=world.write_headers)
    world.client.put("/api/settings", json={"update_check": True}, headers=world.write_headers)
    offer_release(world, "0.3.0")         # the update, which here never answers on the new digest, so it rolls back
    Updater(world.deps, sleep=world.sleep, monotonic=world.clock).run("0.3.0")
    world.client.get("/api/update/progress")
    world.client.post("/api/update/resume", headers=world.write_headers)
    restore_answers(world)                # a restore and its Undo, the list running and stopped, a kept set removed
    restorer = Restorer(world.deps, sleep=world.sleep, monotonic=world.clock)
    restorer.view()
    restorer.run("stamp", "20261120-030000")
    restorer.run("kept", "20261125-093000")
    restorer.remove_kept("20261124-101500")
    for path in ("/api/backups", "/api/restore/progress"):
        world.client.get(path)
    restore_new_answers(world)            # a folder of another computer's backups bound, the link to the restore, unbound
    world.client.get("/api/restore-from")
    world.client.put("/api/restore-from", json={"path": "/home/alex/Old backups"}, headers=world.write_headers)
    world.exec_answers[ExecCmd.SETUP_LINK] = (0, json.dumps({"link": "http://localhost:8420/setup#" + "k" * 43}) + "\n")
    world.client.post("/api/restore-from/link", headers=world.write_headers)
    world.client.put("/api/restore-from", json={"path": None}, headers=world.write_headers)
    world.client.delete("/api/kept/20261124-101500", headers=world.write_headers)
    password_answers(world)               # the household listed, and one password reset
    world.client.get("/api/members")
    world.client.post("/api/reset-password", json={"username": "kit", "password": "correct horse battery staple"},
                      headers=world.write_headers)
    world.deps.engine.stop(STEWARD_ID)
    restorer.view()
    restorer.resume()
    adopt.candidates(world.deps.engine, world.state)    # adopting, refused beside its own install, and letting go
    world.client.post("/api/adopt", json={"name": "steward-steward-1"}, headers=world.write_headers)
    world.client.delete("/api/adopt", headers=world.write_headers)
    world.docker.add_sidecar()            # phone access on and off, its screen's read and the state it shows
    world.docker.ts_status = [tailscale_status()]
    phone = Phone(world.deps, sleep=world.sleep, monotonic=world.clock)
    phone.run_on()
    phone.progress()
    phone.run_off()
    for path in ("/api/phone", "/api/state"):
        world.client.get(path)
    ask = Ask(world.deps, sleep=world.sleep, monotonic=world.clock)    # Ask on, a pairing code, off, the screen's read
    ask.run_on()
    ask.progress()
    world.client.post("/api/ask/code", headers=world.write_headers)
    world.docker.gateway_answers[ExecCmd.GW_STATUS] = (0, json.dumps({    # paired: a local model in Docker on a card,
        "key": True, "paired": True, "pair_waiting": False,                 # a download read and stopped, the app
        "ollama": {"where": "docker", "answering": True, "models": {"sorting": False, "scans": False}}}) + "\n")
    world.docker.probe_answer = (0, b"NVIDIA GeForce RTX 3060, 12288\n", b"")
    checker = Checker(world.deps)
    checker.run(None, None)
    models = Models(world.deps, ask, checker, sleep=world.sleep, monotonic=world.clock)
    models.run_choose("docker")
    models.run_pull("sorting")
    models.progress()
    models.cancel()
    models.check_app()
    models.run_choose(None)
    world.client.get("/api/ask/model")
    ask.run_off()
    world.client.get("/api/ask")


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = World(tmp_path)
    w.record_writes(monkeypatch)
    yield w
    w.docker.close()
