"""The manager's Docker client and compose runner (simple install 3a and 3b): the pinned API version, the only commands
it may run with Steward's image and the settings each takes, the containers it makes (the probe, the runner, the folder
probe and one it reads files from), input that reaches an exec and nothing else, and a compose that never removes
volumes or images. Docker is always the fake in tests/manager_fakes.py."""
import json
import re
import socket
import subprocess
from pathlib import Path
from subprocess import CompletedProcess

import httpx2
import pytest

from steward_manager import engine as engine_module
from steward_manager.compose import COMPOSE, MANAGER_ONLY, Compose, ComposeError
from steward_manager.engine import (ALLOWED_ENV, API, FOLDER_SCRIPT, FREE_SCRIPT, NO_SPACE, NOTICE_ENV, LOOK_ONLY_VOLUMES, LOOK_SCRIPT, VOLUME_PATHS, PATH_ENV, RUNNER_LABEL,
                                    RUNS_IN, STEWARD_UID, TAKES_INPUT, Container, DockerUnreachable, Engine, EngineError, EngineInfo,
                                    ExecCmd, ExecResult, Mount, Volume, demux, no_space)
from steward_manager.steward_exec import BACKUP_STAMP, BadAnswer, parse_backup
from tests.manager_fakes import TAILSCALE_ID, TAILSCALE_LOGIN, frame, run_every_flow, tailscale_status, tar_of

IMAGE = "ghcr.io/steward-money/steward@sha256:" + "a" * 64
DIGEST = "sha256:" + "a" * 64


def test_every_request_uses_the_pinned_api_version(fake_docker):
    e = Engine(fake_docker.transport)
    e.info()
    e.containers()
    e.volumes()
    assert fake_docker.paths and all(p.startswith("/v1.44/") for p in fake_docker.paths)
    assert API == "/v1.44"


def test_no_socket_is_docker_unreachable(tmp_path, monkeypatch):
    def refuse(request):
        raise httpx2.ConnectError("no socket", request=request)
    with pytest.raises(DockerUnreachable):
        Engine(httpx2.MockTransport(refuse)).info()
    # The default transport, on a socket that isn't there: no daemon is ever reached.
    monkeypatch.setattr(engine_module, "SOCKET", str(tmp_path / "docker.sock"))
    with pytest.raises(DockerUnreachable):
        Engine().containers()


def test_a_proxy_in_the_environment_is_never_used(fake_docker, monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:9")
    Engine(fake_docker.transport).info()
    assert fake_docker.paths == ["/v1.44/info"]


def test_dockers_own_error_message_is_kept_with_its_status(fake_docker):
    fake_docker.fail_on("GET", "/volumes", 500, "the disk is full")
    with pytest.raises(EngineError) as e:
        Engine(fake_docker.transport).volumes()
    assert (e.value.status, e.value.message) == (500, "the disk is full")


def test_exec_accepts_only_the_listed_commands(fake_docker):
    with pytest.raises(TypeError):
        Engine(fake_docker.transport).exec("c1", ("sh", "-c", "cat /data/steward.key"))
    with pytest.raises(TypeError):
        Engine(fake_docker.transport).exec("c1", ExecCmd.TIME.value)
    assert fake_docker.paths == []


def test_the_listed_commands_are_exactly_these():
    assert {c.name: c.value for c in ExecCmd} == {
        "SETUP_LINK": ("steward", "setup", "--json"),
        "TIME": ("steward", "machine-check", "time"),
        "SAVE": ("steward", "machine-check", "save"),
        "NOTICE": ("steward", "window-notice", "save"),
        "HEALTH": ("python", "-c", "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8420/api/health')"),
        "CAPABILITIES": ("steward", "capabilities", "--json"),
        "PATHS": ("steward", "paths", "--json"),
        "BACKUP": ("steward", "backup"),
        "BACKUPS": ("steward", "backups", "--json"),
        "RESTORE_CHECK": ("steward", "restore", "--check", "--json"),
        "RESTORE": ("steward", "restore", "--json"),
        "RESTORE_RESUME": ("steward", "restore", "--resume", "--json"),
        "REMOVE_KEPT": ("steward", "remove-kept", "--json"),
        "KEEP": ("steward", "keep", "--json"),
        "PEOPLE": ("steward", "book", "people", "--json"),
        "RESTORE_NEW_STATUS": ("steward", "restore-new-status", "--json"),
        "RESET_PASSWORD": ("steward", "reset-password", "--stdin-json"),
        "TS_STATUS": ("tailscale", "status", "--json"),
        "GW_STATUS": ("steward-gateway", "status", "--json"),
        "GW_SET_KEY": ("steward-gateway", "set-key"),
        "GW_CHECK": ("steward-gateway", "check", "--json"),
        "GW_REMOVE_KEY": ("steward-gateway", "remove-key", "--json"),
        "GW_PAIR": ("steward-gateway", "pair", "--json"),
        "GW_EVAL_NAMES": ("steward-gateway", "eval", "redaction", "--short", "--json"),
        "GW_EVAL_SORTING": ("steward-gateway", "eval", "categorizer", "--short", "--json"),
        "GW_OLLAMA_APP": ("steward-gateway", "ollama-app", "--json"),
        "GW_PULL_SORTING": ("steward-gateway", "pull", "sorting", "--json"),
        "GW_PULL_SCANS": ("steward-gateway", "pull", "scans", "--json"),
        "GW_PULL_STATUS": ("steward-gateway", "pull-status", "--json"),
        "GW_PULL_CANCEL": ("steward-gateway", "pull-cancel"),
    }


def test_each_command_has_exactly_its_settings_and_only_the_reset_and_the_key_take_input():
    paths = {"STEWARD_DATA_DIR", "STEWARD_KEY_FILE", "STEWARD_BACKUP_DIR"}
    assert PATH_ENV == paths and set(ALLOWED_ENV) == set(ExecCmd)
    assert {c.name: set(v) for c, v in ALLOWED_ENV.items() if v} == {
        "SAVE": {"STEWARD_MACHINE_CHECK"}, "NOTICE": {"STEWARD_WINDOW_NOTICE"}, "BACKUP": paths, "BACKUPS": paths, "RESTORE_RESUME": paths, "KEEP": paths,
        "RESTORE_NEW_STATUS": paths,        # in a runner beside a stopped Steward; none when asked of Steward itself
        "RESTORE_CHECK": paths | {"STEWARD_RESTORE_STAMP", "STEWARD_RESTORE_KEPT"},
        "RESTORE": paths | {"STEWARD_RESTORE_STAMP", "STEWARD_RESTORE_KEPT"},
        "REMOVE_KEPT": paths | {"STEWARD_KEPT_ID"}}
    assert TAKES_INPUT == {ExecCmd.RESET_PASSWORD, ExecCmd.GW_SET_KEY}
    assert (RUNNER_LABEL, STEWARD_UID) == ("app.stewardmoney.runner", 1000)


def test_every_command_says_where_it_runs():
    assert set(RUNS_IN) == set(ExecCmd)
    assert {c for c, where in RUNS_IN.items() if where == "gateway"} == {c for c in ExecCmd if c.name.startswith("GW_")}
    assert {c for c, where in RUNS_IN.items() if where == "tailscale"} == {ExecCmd.TS_STATUS}
    assert set(RUNS_IN.values()) == {"steward", "tailscale", "gateway"}
    # Each gateway command is the gateway's own program, and none of Steward's is.
    assert all((c.value[0] == "steward-gateway") == (RUNS_IN[c] == "gateway") for c in ExecCmd)


@pytest.mark.parametrize("container_id", ["../images/x", "c1/../../info", "", "c1?force=true", "-c1"])
def test_a_container_id_that_could_leave_its_path_is_refused(fake_docker, container_id):
    e = Engine(fake_docker.transport)
    with pytest.raises(ValueError):
        e.exec(container_id, ExecCmd.TIME)
    with pytest.raises(ValueError):
        e.logs(container_id)
    assert fake_docker.paths == []


@pytest.mark.parametrize("cmd, env, error", [
    (ExecCmd.TIME, {"STEWARD_MACHINE_CHECK": "{}"}, TypeError),
    (ExecCmd.SETUP_LINK, {"STEWARD_MACHINE_CHECK": "{}"}, TypeError),
    (ExecCmd.SAVE, {"STEWARD_DATA_DIR": "/tmp"}, TypeError),
    (ExecCmd.SAVE, {"STEWARD_MACHINE_CHECK": "{}", "PATH": "/tmp"}, TypeError),
    (ExecCmd.SAVE, {"STEWARD_MACHINE_CHECK": 1}, ValueError),
    (ExecCmd.SAVE, {"STEWARD_WINDOW_NOTICE": "{}"}, TypeError),
    (ExecCmd.NOTICE, {"STEWARD_MACHINE_CHECK": "{}"}, TypeError),
    (ExecCmd.NOTICE, {"STEWARD_WINDOW_NOTICE": "{}", "STEWARD_DATA_DIR": "/data"}, TypeError),
    (ExecCmd.NOTICE, {"STEWARD_WINDOW_NOTICE": None}, ValueError),
    (ExecCmd.NOTICE, {"STEWARD_WINDOW_NOTICE": "x" * 1025}, ValueError),
    (ExecCmd.NOTICE, {"STEWARD_WINDOW_NOTICE": "é" * 513}, ValueError),      # 1026 bytes in 513 characters
    (ExecCmd.BACKUPS, {"STEWARD_BACKUP_DIR": "/backups/../data"}, ValueError),
])
def test_a_command_takes_only_its_own_settings(fake_docker, cmd, env, error):
    with pytest.raises(error):
        Engine(fake_docker.transport).exec("c1", cmd, env=env)
    assert fake_docker.paths == []


def test_a_command_with_settings_sends_them(fake_docker):
    Engine(fake_docker.transport).exec("c1", ExecCmd.RESTORE_CHECK, env={"STEWARD_DATA_DIR": "/data",
                                                                          "STEWARD_RESTORE_STAMP": "20261120-030000"})
    (body,) = fake_docker.bodies("POST", "/containers/c1/exec")
    assert body["Env"] == ["STEWARD_DATA_DIR=/data", "STEWARD_RESTORE_STAMP=20261120-030000"]


def test_save_sends_its_one_name_and_the_others_send_none(fake_docker):
    e = Engine(fake_docker.transport)
    e.exec("c1", ExecCmd.SAVE, env={"STEWARD_MACHINE_CHECK": '{"state": "measured"}'})
    e.exec("c1", ExecCmd.TIME)
    save, time = fake_docker.bodies("POST", "/containers/c1/exec")
    assert save["Env"] == ['STEWARD_MACHINE_CHECK={"state": "measured"}'] and "Env" not in time
    assert save["Cmd"] == ["steward", "machine-check", "save"] and time["Cmd"] == ["steward", "machine-check", "time"]
    assert all(b["AttachStdout"] and b["AttachStderr"] and not b.get("Tty") and not b.get("Privileged")
               and "User" not in b for b in (save, time))


def test_the_notice_takes_one_setting_no_input_and_runs_in_steward(fake_docker):
    assert (ExecCmd.NOTICE.value, NOTICE_ENV) == (("steward", "window-notice", "save"), "STEWARD_WINDOW_NOTICE")
    assert ALLOWED_ENV[ExecCmd.NOTICE] == {NOTICE_ENV} and RUNS_IN[ExecCmd.NOTICE] == "steward"
    assert ExecCmd.NOTICE not in TAKES_INPUT
    Engine(fake_docker.transport).exec("c1", ExecCmd.NOTICE, env={NOTICE_ENV: "x" * 1024})    # the limit itself passes
    (body,) = fake_docker.bodies("POST", "/containers/c1/exec")
    assert body["Cmd"] == ["steward", "window-notice", "save"] and body["Env"] == [NOTICE_ENV + "=" + "x" * 1024]
    assert not body.get("AttachStdin") and not body.get("Tty") and "User" not in body


def test_exec_reads_both_streams_and_the_exit_code(fake_docker):
    fake_docker.exec_answers[ExecCmd.SETUP_LINK] = (3, b'{"already": true}', b"already set up\n")
    result = Engine(fake_docker.transport).exec("c1", ExecCmd.SETUP_LINK)
    assert result == ExecResult(code=3, stdout=b'{"already": true}', stderr=b"already set up\n")
    assert fake_docker.paths == ["/v1.44/containers/c1/exec", "/v1.44/exec/exec1/start", "/v1.44/exec/exec1/json"]


def test_an_exec_into_a_stopped_container_is_an_engine_error(fake_docker):
    fake_docker.fail_on("POST", "/containers/c1/exec", 409, "container c1 is not running")
    with pytest.raises(EngineError) as e:
        Engine(fake_docker.transport).exec("c1", ExecCmd.HEALTH)
    assert e.value.status == 409


def test_demux_splits_the_streams_in_order():
    body = frame(1, b"one ") + frame(2, b"warn ") + frame(1, b"two") + frame(2, b"!")
    assert demux(body) == (b"one two", b"warn !")
    assert demux(b"") == (b"", b"")


@pytest.mark.parametrize("body", [b"\x01\x00\x00", frame(1, b"abc")[:-1], frame(3, b"x"), b"plain text, no frames"])
def test_a_stream_that_is_not_dockers_frames_is_an_engine_error(body):
    with pytest.raises(EngineError):
        demux(body)


def test_logs_keep_the_order_steward_wrote_them(fake_docker):
    fake_docker.container_logs["c1"] = frame(1, b"starting\n") + frame(2, b"a warning\n") + frame(1, b"ready\n")
    assert Engine(fake_docker.transport).logs("c1") == "starting\na warning\nready\n"
    (req,) = fake_docker.requests
    assert dict(req.url.params) == {"stdout": "true", "stderr": "true", "tail": "40"}


def test_no_container_the_manager_makes_mounts_stewards_data(fake_docker):
    Engine(fake_docker.transport).probe(IMAGE, ("nvidia-smi",), gpu=True)
    (create,) = fake_docker.bodies("POST", "/containers/create")
    hc = create["HostConfig"]
    empty = [{"Type": "tmpfs", "Target": p} for p in VOLUME_PATHS]    # empty memory, no source: nothing of Steward's
    assert hc["NetworkMode"] == "none" and hc["Mounts"] == empty and hc["Binds"] == [] and "PortBindings" not in hc
    assert hc["CapDrop"] == ["ALL"] and hc["ReadonlyRootfs"] is True
    assert hc == {"NetworkMode": "none", "ReadonlyRootfs": True, "CapDrop": ["ALL"],
                  "SecurityOpt": ["no-new-privileges:true"], "Mounts": empty, "Binds": [], "AutoRemove": False,
                  "DeviceRequests": [{"Driver": "nvidia", "Count": -1, "Capabilities": [["gpu"]]}]}
    assert create["Image"] == IMAGE and create["Entrypoint"] == ["nvidia-smi"] and "ExposedPorts" not in create
    assert "docker.sock" not in json.dumps(create)


def test_a_probe_runs_an_image_by_its_local_id(fake_docker):
    """An adopted install's image is the one it runs, named by its local ID."""
    Engine(fake_docker.transport).probe("sha256:" + "6" * 64, ("nvidia-smi",), gpu=True)
    (create,) = fake_docker.bodies("POST", "/containers/create")
    assert create["Image"] == "sha256:" + "6" * 64 and create["HostConfig"]["NetworkMode"] == "none"


def test_a_probe_without_a_card_asks_for_no_device(fake_docker):
    Engine(fake_docker.transport).probe(IMAGE, ("nvidia-smi",), gpu=False)
    (create,) = fake_docker.bodies("POST", "/containers/create")
    assert "DeviceRequests" not in create["HostConfig"]


def test_the_probe_answers_with_its_exit_code_and_output_and_is_removed(fake_docker):
    fake_docker.probe_answer = (0, b"NVIDIA GeForce RTX 4060, 8188\n", b"")
    result = Engine(fake_docker.transport).probe(IMAGE, ("nvidia-smi", "--format=csv,noheader"), gpu=True)
    assert result == ExecResult(0, b"NVIDIA GeForce RTX 4060, 8188\n", b"")
    assert fake_docker.removed_containers == ["probe1"]
    last = fake_docker.requests[-1]
    assert last.method == "DELETE" and dict(last.url.params) == {"force": "true"}


@pytest.mark.parametrize("step", ["start", "wait", "logs"])
def test_the_probe_is_removed_even_when_it_fails(fake_docker, step):
    fake_docker.fail_on("GET" if step == "logs" else "POST", f"/containers/probe1/{step}", 500, "could not start")
    with pytest.raises(EngineError):
        Engine(fake_docker.transport).probe(IMAGE, ("nvidia-smi",), gpu=True)
    assert fake_docker.removed_containers == ["probe1"]


def test_a_probe_docker_cannot_create_leaves_nothing_to_remove(fake_docker):
    fake_docker.fail_on("POST", "/containers/create", 500, "could not select device driver \"nvidia\"")
    with pytest.raises(EngineError) as e:
        Engine(fake_docker.transport).probe(IMAGE, ("nvidia-smi",), gpu=True)
    assert "could not select device driver" in e.value.message and fake_docker.removed_containers == []


@pytest.mark.parametrize("image, entrypoint", [
    ("ghcr.io/steward-money/steward:latest", ("nvidia-smi",)),
    ("ghcr.io/steward-money/steward", ("nvidia-smi",)),
    (IMAGE, ()),
    (IMAGE, ("nvidia-smi", 3)),
])
def test_a_probe_runs_only_a_pinned_image_with_an_entrypoint(fake_docker, image, entrypoint):
    with pytest.raises(ValueError):
        Engine(fake_docker.transport).probe(image, entrypoint, gpu=False)
    assert fake_docker.paths == []


def test_pull_reports_progress_and_raises_on_an_error_line(fake_docker):
    seen = []
    Engine(fake_docker.transport).pull("ghcr.io/steward-money/steward", DIGEST, lambda *sums: seen.append(sums))
    (req,) = fake_docker.requests
    assert req.method == "POST" and req.url.path == "/v1.44/images/create"
    assert dict(req.url.params) == {"fromImage": IMAGE}
    assert seen[0] == (100, 300) and seen[-1] == (1000, 1000)
    assert all(a[0] <= b[0] for a, b in zip(seen, seen[1:])), "progress never goes backwards"
    assert IMAGE in fake_docker.images

    fake_docker.pull_lines = [{"status": "Downloading", "id": "l1", "progressDetail": {"current": 5, "total": 10}},
                              {"errorDetail": {"message": "unauthorized"}, "error": "unauthorized"}]
    with pytest.raises(EngineError) as e:
        Engine(fake_docker.transport).pull("ghcr.io/steward-money/steward", DIGEST, lambda done, total: None)
    assert e.value.message == "unauthorized"


@pytest.mark.parametrize("repo, digest", [
    ("ghcr.io/steward-money/steward", "latest"),
    ("ghcr.io/steward-money/steward", "sha256:" + "a" * 63),
    ("ghcr.io/steward-money/steward:v0.2.0", DIGEST),
    ("ghcr.io/steward-money/steward&fromSrc=x", DIGEST),
])
def test_pull_takes_only_a_repository_and_a_digest(fake_docker, repo, digest):
    with pytest.raises(ValueError):
        Engine(fake_docker.transport).pull(repo, digest, lambda done, total: None)
    assert fake_docker.paths == []


def test_remove_image_names_the_pinned_reference(fake_docker):
    fake_docker.images.add(IMAGE)
    Engine(fake_docker.transport).remove_image(IMAGE)
    assert fake_docker.removed_images == [IMAGE] and fake_docker.paths == [f"/v1.44/images/{IMAGE}"]
    with pytest.raises(ValueError):
        Engine(fake_docker.transport).remove_image("../containers/c1")


def test_has_image_creates_a_container_of_it_never_started_and_removes_it(fake_docker):
    """Creating a container never pulls: an image Docker doesn't have is its 404, and nothing is fetched."""
    ref = "ghcr.io/steward-money/steward-gateway@" + DIGEST
    fake_docker.images.add(ref)
    assert Engine(fake_docker.transport).has_image(ref) is True
    (body,) = fake_docker.bodies("POST", "/containers/create")
    assert body["Image"] == ref and body["HostConfig"]["NetworkMode"] == "none"
    assert fake_docker.started == [] and fake_docker.removed_containers == fake_docker.created
    fake_docker.images.discard(ref)
    assert Engine(fake_docker.transport).has_image(ref) is False
    assert not any(p.endswith("/images/create") for p in fake_docker.paths)
    with pytest.raises(ValueError):
        Engine(fake_docker.transport).has_image("../containers/c1")


def test_info_reads_docker_desktop_and_its_kernel(fake_docker):
    fake_docker.info = {"NCPU": 6, "MemTotal": 8 * 2**30, "Architecture": "x86_64",
                        "KernelVersion": "6.6.87.2-microsoft-standard-WSL2", "OperatingSystem": "Docker Desktop"}
    assert Engine(fake_docker.transport).info() == EngineInfo(
        cpus=6, memory_bytes=8 * 2**30, arch="x86_64", kernel="6.6.87.2-microsoft-standard-WSL2", desktop=True)
    fake_docker.info = {**fake_docker.info, "OperatingSystem": "Ubuntu 24.04 LTS", "Architecture": "aarch64"}
    info = Engine(fake_docker.transport).info()
    assert info.desktop is False and info.arch == "aarch64"


def test_containers_include_stopped_ones_with_their_mounts(fake_docker):
    fake_docker.add_container("c1", "steward:0.1.2", labels={"com.docker.compose.project": "steward"},
                              state="exited", mounts=({"Type": "volume", "Name": "steward_steward-data",
                                                       "Source": "/var/lib/docker/volumes/steward_steward-data/_data",
                                                       "Destination": "/data"},
                                                      {"Type": "bind", "Source": "/volume1/docker/steward/data",
                                                       "Destination": "/data2"}))
    (c,) = Engine(fake_docker.transport).containers()
    assert c == Container(id="c1", image="steward:0.1.2", labels={"com.docker.compose.project": "steward"},
                          state="exited", mounts=(
                              Mount("volume", "steward_steward-data",
                                    "/var/lib/docker/volumes/steward_steward-data/_data", "/data"),
                              Mount("bind", None, "/volume1/docker/steward/data", "/data2")), name="c1")


def test_a_container_is_named_as_docker_ps_shows_it(fake_docker):
    fake_docker.add_container("a" * 64, "steward:0.1.2", names=("steward-steward-1",))
    fake_docker.add_container("b" * 64, "steward:0.1.2")
    fake_docker.containers[-1]["Names"] = []
    assert [c.name for c in Engine(fake_docker.transport).containers()] == ["steward-steward-1", "b" * 12]


def test_volumes_with_no_labels_have_an_empty_set(fake_docker):
    fake_docker.add_volume("steward_steward-data")
    fake_docker.add_volume("steward-manager", {"com.docker.compose.project": "steward"})
    assert Engine(fake_docker.transport).volumes() == [
        Volume("steward_steward-data", {}), Volume("steward-manager", {"com.docker.compose.project": "steward"})]


@pytest.mark.parametrize("status, health", [
    ("Up 2 minutes (healthy)", "healthy"), ("Up 9 seconds (health: starting)", "starting"),
    ("Up 3 hours (unhealthy)", "unhealthy"), ("Up 2 minutes", None), ("Exited (0) 5 minutes ago", None)])
def test_a_containers_image_id_and_health_come_from_the_list(fake_docker, status, health):
    fake_docker.add_container("c1", "steward:0.1.2", image_id="sha256:" + "1" * 64, status=status)
    (c,) = Engine(fake_docker.transport).containers()
    assert (c.image_id, c.health) == ("sha256:" + "1" * 64, health)


# 3b: the manager never inspects a container

def test_the_manager_never_inspects_a_container(world):
    world.exec_answers[ExecCmd.PATHS] = (0, json.dumps({"data_dir": "/data", "key_path": "/data/steward.key",
                                                        "backups_dir": "/data/backups"}) + "\n")
    run_every_flow(world)
    assert "/v1.44/containers/create" in world.docker.paths, "the flows ran"
    assert not [p for p in world.docker.paths if re.fullmatch(r"/v1\.44/containers/[^/]+/json", p)]


# 3b: stop and start

def test_stop_and_start_name_the_container(fake_docker):
    fake_docker.add_container("c1", "steward:0.1.2")
    e = Engine(fake_docker.transport)
    e.stop("c1", timeout_s=45)
    e.start("c1")
    stop, start = fake_docker.requests
    assert (stop.method, stop.url.path, dict(stop.url.params)) == ("POST", "/v1.44/containers/c1/stop", {"t": "45"})
    assert (start.method, start.url.path) == ("POST", "/v1.44/containers/c1/start")
    with pytest.raises(ValueError):
        e.stop("../images/x")
    with pytest.raises(ValueError):
        e.start("c1?force=true")
    assert len(fake_docker.requests) == 2


# 3b: the runner

IMAGE_ID = "sha256:" + "1" * 64
STAMP = "20261120-030000"


def test_the_runner_borrows_stewards_mounts_and_nothing_else(fake_docker):
    Engine(fake_docker.transport).run_once(IMAGE_ID, ExecCmd.RESTORE, volumes_from="c1",
                                           env={"STEWARD_RESTORE_STAMP": STAMP, "STEWARD_DATA_DIR": "/data"})
    (body,) = fake_docker.bodies("POST", "/containers/create")
    hc = body["HostConfig"]
    assert hc["VolumesFrom"] == ["c1:rw"] and hc["NetworkMode"] == "none" and hc["Mounts"] == hc["Binds"] == []
    assert "PortBindings" not in hc and hc["CapDrop"] == ["ALL"] and body["Cmd"] == ["steward", "restore", "--json"]
    assert hc == {"NetworkMode": "none", "VolumesFrom": ["c1:rw"], "ReadonlyRootfs": True,
                  "Tmpfs": {"/tmp": "rw,noexec,nosuid,size=64m"}, "CapDrop": ["ALL"],
                  "SecurityOpt": ["no-new-privileges:true"], "Mounts": [], "Binds": [], "AutoRemove": False}
    assert body["Image"] == IMAGE_ID and body["Labels"] == {RUNNER_LABEL: "1"} and "User" not in body
    assert body["Env"] == [f"STEWARD_RESTORE_STAMP={STAMP}", "STEWARD_DATA_DIR=/data"]
    assert "ExposedPorts" not in body and "docker.sock" not in json.dumps(body)


def test_the_runner_answers_with_its_output_and_is_removed(fake_docker):
    fake_docker.run_answers[ExecCmd.BACKUP] = (0, b"/data/backups/steward-directory-20261120-030000.db\n", b"warn\n")
    r = Engine(fake_docker.transport).run_once(IMAGE_ID, ExecCmd.BACKUP, volumes_from="c1", timeout_s=600)
    assert r == ExecResult(0, b"/data/backups/steward-directory-20261120-030000.db\n", b"warn\n")
    steps = [(q.method, q.url.path.removeprefix(API)) for q in fake_docker.requests]
    assert steps == [("POST", "/containers/create"), ("POST", "/containers/probe1/start"),
                     ("POST", "/containers/probe1/wait"), ("GET", "/containers/probe1/logs"),
                     ("DELETE", "/containers/probe1")]
    assert dict(fake_docker.requests[-1].url.params) == {"force": "true"}


@pytest.mark.parametrize("step", ["start", "wait", "logs"])
def test_the_runner_is_removed_even_when_it_fails(fake_docker, step):
    fake_docker.fail_on("GET" if step == "logs" else "POST", f"/containers/probe1/{step}", 500, "it broke")
    with pytest.raises(EngineError):
        Engine(fake_docker.transport).run_once(IMAGE_ID, ExecCmd.BACKUP, volumes_from="c1")
    assert fake_docker.removed_containers == ["probe1"]


@pytest.mark.parametrize("cmd, env", [
    (ExecCmd.RESTORE, {"PATH": "/x"}),
    (ExecCmd.RESTORE, {"STEWARD_RESTORE_STAMP": "2026;rm"}),
    (ExecCmd.RESTORE, {"STEWARD_RESTORE_KEPT": "20261120-0300001"}),
    (ExecCmd.BACKUP, {"STEWARD_DATA_DIR": "data"}),
    (ExecCmd.BACKUP, {"STEWARD_DATA_DIR": "/data/../etc"}),
    (ExecCmd.BACKUP, {"STEWARD_DATA_DIR": "/data\n/x"}),
    (ExecCmd.BACKUP, {"STEWARD_BACKUP_DIR": "/" + "b" * 400}),
    (ExecCmd.BACKUP, {"STEWARD_KEY_FILE": None}),
    (ExecCmd.PEOPLE, {"STEWARD_DATA_DIR": "/data"}),
    (ExecCmd.HEALTH, {"STEWARD_KEPT_ID": STAMP}),
    (ExecCmd.REMOVE_KEPT, {"STEWARD_KEPT_ID": "../" + STAMP}),
    (ExecCmd.KEEP, {"STEWARD_KEPT_ID": STAMP}),
    (ExecCmd.KEEP, {"STEWARD_DATA_DIR": "/data/../etc"}),
])
def test_only_the_named_settings_pass_and_only_in_their_shape(fake_docker, cmd, env):
    e = Engine(fake_docker.transport)
    with pytest.raises((TypeError, ValueError)):
        e.run_once(IMAGE_ID, cmd, volumes_from="c1", env=env)
    with pytest.raises((TypeError, ValueError)):
        e.exec("c1", cmd, env=env)
    assert fake_docker.paths == []


def test_a_setting_in_its_shape_passes(fake_docker):
    e = Engine(fake_docker.transport)
    e.run_once(IMAGE_ID, ExecCmd.REMOVE_KEPT, volumes_from="c1",
               env={"STEWARD_KEPT_ID": STAMP, "STEWARD_BACKUP_DIR": "/run/desktop/mnt/host/c/Users/alex/Steward backups",
                    "STEWARD_KEY_FILE": "/run/secrets/steward_key"})
    assert len(fake_docker.bodies("POST", "/containers/create")) == 1


@pytest.mark.parametrize("image, volumes_from", [
    ("ghcr.io/steward-money/steward:latest", "c1"), ("sha256:" + "1" * 63, "c1"), (IMAGE_ID, "../c1"), (IMAGE_ID, "")])
def test_the_runner_runs_only_a_pinned_image_beside_a_named_container(fake_docker, image, volumes_from):
    with pytest.raises(ValueError):
        Engine(fake_docker.transport).run_once(image, ExecCmd.BACKUP, volumes_from=volumes_from)
    with pytest.raises(TypeError):
        Engine(fake_docker.transport).run_once(IMAGE_ID, ("steward", "backup"), volumes_from="c1")
    assert fake_docker.paths == []


# 3b: the folder probe

def test_the_folder_probe_mounts_only_the_folder(fake_docker):
    fake_docker.probe_answer = (3, b"", b"")
    source = "/run/desktop/mnt/host/c/Users/alex/Documents/Steward backups"
    r = Engine(fake_docker.transport).folder_probe(IMAGE_ID, source)
    assert r.code == 3
    (body,) = fake_docker.bodies("POST", "/containers/create")
    hc = body["HostConfig"]
    assert hc["Mounts"] == [{"Type": "bind", "Source": source, "Target": "/backups",
                             "BindOptions": {"CreateMountpoint": True}}] + [
                            {"Type": "tmpfs", "Target": p} for p in VOLUME_PATHS]
    assert hc["NetworkMode"] == "none" and hc["ReadonlyRootfs"] is True and "PortBindings" not in hc
    assert hc["CapDrop"] == ["ALL"] and hc["CapAdd"] == ["CHOWN", "SETUID", "SETGID"]
    assert not hc.get("Binds") and not hc.get("VolumesFrom")
    assert body["User"] == "0:0" and body["Cmd"] == ["python", "-c", FOLDER_SCRIPT] and body["Image"] == IMAGE_ID
    assert fake_docker.removed_containers == ["probe1"]


def test_the_folder_script_proves_a_write_as_stewards_user():
    compile(FOLDER_SCRIPT, "<folder>", "exec")
    assert "/backups" in FOLDER_SCRIPT and str(STEWARD_UID) in FOLDER_SCRIPT and ".steward-write-check" in FOLDER_SCRIPT
    for step in ("os.chown", "os.setuid", "os.fsync", "os.unlink"):
        assert step in FOLDER_SCRIPT


@pytest.mark.parametrize("source", ["backups", "/a/../etc", "/a\0b", "/" + "x" * 401])
def test_the_folder_probe_takes_only_a_plain_absolute_folder(fake_docker, source):
    with pytest.raises(ValueError):
        Engine(fake_docker.transport).folder_probe(IMAGE_ID, source)
    assert fake_docker.paths == []


@pytest.mark.parametrize("step", ["start", "wait"])
def test_the_folder_probe_is_removed_even_when_it_fails(fake_docker, step):
    fake_docker.fail_on("POST", f"/containers/probe1/{step}", 500, "mount denied")
    with pytest.raises(EngineError):
        Engine(fake_docker.transport).folder_probe(IMAGE_ID, "/home/alex/Steward backups")
    assert fake_docker.removed_containers == ["probe1"]


# 3c: the restore folder's look

def test_the_folder_look_binds_one_folder_read_only_and_makes_none(fake_docker):
    source = "/run/desktop/mnt/host/c/Users/alex/OneDrive/Steward backups"
    Engine(fake_docker.transport).folder_look(IMAGE, source)
    (create,) = fake_docker.bodies("POST", "/containers/create")
    hc = create["HostConfig"]
    binds = [m for m in hc["Mounts"] if m["Type"] == "bind"]
    assert binds == [{"Type": "bind", "Source": source, "Target": "/restore-from", "ReadOnly": True}]
    assert hc["NetworkMode"] == "none" and hc["CapDrop"] == ["ALL"] and "CapAdd" not in hc
    assert hc["ReadonlyRootfs"] is True and not hc.get("Binds") and not hc.get("VolumesFrom")
    assert create["User"] == "1000:1000" and create["Cmd"] == ["python", "-c", LOOK_SCRIPT]
    assert "docker.sock" not in json.dumps(create) and "CreateMountpoint" not in json.dumps(create)
    assert fake_docker.removed_containers == ["probe1"]


def test_asking_whether_a_folder_is_there_makes_none_and_starts_nothing(fake_docker):
    """Project 8: the drive under one of Docker Desktop's roots. A bind without CreateMountpoint is refused when the
    source isn't there, where the probe's would make it."""
    engine = Engine(fake_docker.transport)
    assert engine.bind_there(IMAGE, "/host_mnt/c") is True
    (create,) = fake_docker.bodies("POST", "/containers/create")
    hc = create["HostConfig"]
    assert [m for m in hc["Mounts"] if m["Type"] == "bind"] == [
        {"Type": "bind", "Source": "/host_mnt/c", "Target": "/there", "ReadOnly": True}]
    assert {"Type": "tmpfs", "Target": "/data"} in hc["Mounts"] and hc["NetworkMode"] == "none" and not hc.get("Binds")
    assert "CreateMountpoint" not in json.dumps(create) and "docker.sock" not in json.dumps(create)
    assert fake_docker.started == [] and fake_docker.removed_containers == ["probe1"]
    fake_docker.unreachable("/run/desktop/mnt/host")
    assert engine.bind_there(IMAGE, "/run/desktop/mnt/host/c") is False
    assert fake_docker.made_in_docker == [] and fake_docker.created == ["probe1"]


def test_asking_whether_a_folder_is_there_passes_on_what_isnt_dockers_refusal(fake_docker):
    fake_docker.fail_on("POST", "/containers/create", 500, "no")
    with pytest.raises(EngineError):
        Engine(fake_docker.transport).bind_there(IMAGE, "/host_mnt/c")
    for source in ("relative", "/host_mnt/../etc", ""):
        with pytest.raises(ValueError):
            Engine(fake_docker.transport).bind_there(IMAGE, source)
    with pytest.raises(ValueError):
        Engine(fake_docker.transport).bind_there(IMAGE_ID, "/host_mnt/c")       # an image whose volumes aren't known


def test_the_look_script_only_lists_the_folder_and_exits_3_when_it_cannot():
    compile(LOOK_SCRIPT, "<look>", "exec")
    assert "os.listdir" in LOOK_SCRIPT and "/restore-from" in LOOK_SCRIPT and "sys.exit(3)" in LOOK_SCRIPT
    for write in ("open(", "os.chown", "os.unlink", "os.mkdir", "os.write", "os.setuid"):
        assert write not in LOOK_SCRIPT


@pytest.mark.parametrize("source", ["restore", "/a/../etc", "/a\0b", "/" + "x" * 401])
def test_the_folder_look_takes_only_a_plain_absolute_folder(fake_docker, source):
    with pytest.raises(ValueError):
        Engine(fake_docker.transport).folder_look(IMAGE, source)
    assert fake_docker.paths == []


@pytest.mark.parametrize("step", ["start", "wait"])
def test_the_folder_look_is_removed_even_when_it_fails(fake_docker, step):
    fake_docker.fail_on("POST", f"/containers/probe1/{step}", 500, "mount denied")
    with pytest.raises(EngineError):
        Engine(fake_docker.transport).folder_look(IMAGE, "/home/alex/Old backups")
    assert fake_docker.removed_containers == ["probe1"]


# 3b: files read from an image that never starts

MANAGER = "ghcr.io/steward-money/steward-manager@sha256:" + "2" * 64
NAMES = frozenset({"compose.yml", "tailscale/serve.json"})


def test_files_are_read_from_an_image_that_never_starts(fake_docker):
    fake_docker.archive = tar_of("project", [
        ("compose.yml", b"services: {}\n"), ("tailscale/serve.json", b"{}\n"), ("extra.yml", b"no"),
        ("../x", b"outside"), ("big.yml", b"x" * 2_000_000)])
    files = Engine(fake_docker.transport).read_files(MANAGER, "/app/project", NAMES | {"big.yml"})
    assert files == {"compose.yml": b"services: {}\n", "tailscale/serve.json": b"{}\n"}
    (body,) = fake_docker.bodies("POST", "/containers/create")
    assert body["Image"] == MANAGER and body["NetworkDisabled"] is True
    assert body["HostConfig"] == {"NetworkMode": "none", "Mounts": [{"Type": "tmpfs", "Target": "/state"}], "Binds": []}
    assert not [p for p in fake_docker.paths if p.endswith("/start")]
    archive = next(r for r in fake_docker.requests if r.url.path.endswith("/archive"))
    assert archive.method == "GET" and dict(archive.url.params) == {"path": "/app/project"}
    assert fake_docker.removed_containers == ["probe1"]


def test_a_symlink_is_never_followed_for_a_file(fake_docker):
    fake_docker.archive = tar_of("project", [("compose.yml", "/etc/passwd"), ("tailscale/serve.json", b"{}\n")])
    assert Engine(fake_docker.transport).read_files(MANAGER, "/app/project", NAMES) == {"tailscale/serve.json": b"{}\n"}


def test_an_archive_that_is_not_a_tar_is_an_engine_error_and_the_container_is_removed(fake_docker):
    fake_docker.archive = b"not a tar at all" * 100
    with pytest.raises(EngineError):
        Engine(fake_docker.transport).read_files(MANAGER, "/app/project", NAMES)
    assert fake_docker.removed_containers == ["probe1"]


@pytest.mark.parametrize("image, path, names", [
    ("ghcr.io/steward-money/steward-manager:0.3.0", "/app/project", NAMES),
    (MANAGER, "app/project", NAMES), (MANAGER, "/app/../etc", NAMES),
    (MANAGER, "/app/project", frozenset({"../compose.yml"})), (MANAGER, "/app/project", frozenset({"/etc/passwd"}))])
def test_files_are_read_only_from_a_pinned_image_and_a_plain_path(fake_docker, image, path, names):
    with pytest.raises(ValueError):
        Engine(fake_docker.transport).read_files(image, path, names)
    assert fake_docker.paths == []


# A container made only to look at an image (never started) gets a tmpfs at each path the image declares a VOLUME
# for, so Docker makes no anonymous volume for it: no volume is ever removed, so one made would stay.

ROOT = Path(__file__).resolve().parents[1]


def _volume_lines(dockerfile: Path) -> tuple[str, ...]:
    paths: list[str] = []
    for line in dockerfile.read_text().splitlines():
        if line.strip().upper().startswith("VOLUME "):
            rest = line.strip()[len("VOLUME "):].strip()
            paths += json.loads(rest) if rest.startswith("[") else rest.split()
    return tuple(paths)


def test_the_look_only_volume_table_is_every_release_images_dockerfile_volume_lines():
    import yaml
    release = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())
    built = {f"ghcr.io/steward-money/{m['image']}": m["file"]
             for job in release["jobs"].values() for m in job.get("strategy", {}).get("matrix", {}).get("include", [])
             if "image" in m and "file" in m}
    assert set(built) == {"ghcr.io/steward-money/steward", "ghcr.io/steward-money/steward-proxy",
                          "ghcr.io/steward-money/steward-gateway", "ghcr.io/steward-money/steward-manager"}
    assert LOOK_ONLY_VOLUMES == {repo: _volume_lines(ROOT / file) for repo, file in built.items()}
    for variant in ("Dockerfile.cuda", "Dockerfile.rocm"):        # the gateway's other builds declare the same
        assert _volume_lines(ROOT / "deploy/gateway" / variant) == LOOK_ONLY_VOLUMES["ghcr.io/steward-money/steward-gateway"]


@pytest.mark.parametrize("repo", sorted(LOOK_ONLY_VOLUMES))
def test_a_container_made_only_to_look_at_an_image_has_a_tmpfs_at_each_of_its_volumes(fake_docker, repo):
    ref = f"{repo}@{DIGEST}"
    fake_docker.images.add(ref)
    fake_docker.archive = tar_of("project", [("compose.yml", b"services: {}\n")])
    engine = Engine(fake_docker.transport)
    assert engine.has_image(ref) is True
    engine.read_files(ref, "/app/project", NAMES)
    want = [{"Type": "tmpfs", "Target": p} for p in LOOK_ONLY_VOLUMES[repo]]
    bodies = fake_docker.bodies("POST", "/containers/create")
    assert len(bodies) == 2
    for body in bodies:
        assert body["HostConfig"] == {"NetworkMode": "none", "Mounts": want, "Binds": []}
    assert fake_docker.started == []


@pytest.mark.parametrize("image", ["sha256:" + "a" * 64, "ghcr.io/other/thing@" + DIGEST,
                                   "docker.io/ollama/ollama@" + DIGEST])
def test_an_image_whose_volumes_arent_known_is_never_looked_at(fake_docker, image):
    with pytest.raises(ValueError):
        Engine(fake_docker.transport).has_image(image)
    with pytest.raises(ValueError):
        Engine(fake_docker.transport).read_files(image, "/app/project", NAMES)
    assert fake_docker.paths == []


def test_every_container_the_engine_creates_is_run_or_made_only_to_look_with_its_volumes_covered():
    """The class: a new create that is never started, outside _look_only, would make anonymous volumes again. The
    setup window is the one kept container: its spec binds the manager's own volume at the one path its image declares,
    so it makes none either."""
    import ast
    from steward_manager.engine import window_spec
    tree = ast.parse(Path(engine_module.__file__).read_text())
    creating = sorted(f.name for f in ast.walk(tree) if isinstance(f, ast.FunctionDef)
                      and any(isinstance(n, ast.Constant) and n.value == "/containers/create" for n in ast.walk(f)))
    assert creating == ["_look_only", "_run_removed", "create_window"]
    binds = window_spec("sha256:" + "a" * 64, None)["HostConfig"]["Binds"]
    assert {b.split(":")[1] for b in binds} >= set(LOOK_ONLY_VOLUMES["ghcr.io/steward-money/steward-manager"])
    looking = sorted(f.name for f in ast.walk(tree) if isinstance(f, ast.FunctionDef)
                     and any(isinstance(n, ast.Attribute) and n.attr == "_look_only" for n in ast.walk(f)))
    assert looking == ["bind_there", "has_image", "read_files"]


# 3b: exec with input

def test_input_reaches_the_exec_and_nowhere_else(fake_raw_docker, caplog):
    r = Engine(fake_raw_docker.transport, connect=fake_raw_docker.connect).exec_stdin(
        "c1", ExecCmd.RESET_PASSWORD, b'{"p":"s3cret pass"}\n')
    assert fake_raw_docker.stdin == b'{"p":"s3cret pass"}\n' and r.code == 0
    assert b"s3cret" not in json.dumps(fake_raw_docker.request_bodies).encode() and "s3cret" not in caplog.text
    (create,) = fake_raw_docker.bodies("POST", "/containers/c1/exec")
    assert create == {"Cmd": ["steward", "reset-password", "--stdin-json"], "AttachStdin": True,
                      "AttachStdout": True, "AttachStderr": True, "Tty": False}
    (raw,) = fake_raw_docker.raw_requests
    assert raw["head"][0] == "POST /v1.44/exec/exec1/start HTTP/1.1"
    assert {"Connection: Upgrade", "Upgrade: tcp"} <= set(raw["head"]) and raw["body"] == {"Detach": False,
                                                                                           "Tty": False}


def test_exec_with_input_reads_both_streams_and_the_exit_code(fake_raw_docker):
    fake_raw_docker.exec_answers[ExecCmd.RESET_PASSWORD] = (4, b'{"error": "no_user"}\n', b"no such user\n")
    r = Engine(fake_raw_docker.transport, connect=fake_raw_docker.connect).exec_stdin(
        "c1", ExecCmd.RESET_PASSWORD, b"{}\n")
    assert r == ExecResult(4, b'{"error": "no_user"}\n', b"no such user\n")
    assert fake_raw_docker.paths == ["/v1.44/containers/c1/exec", "/v1.44/exec/exec1/json"]


def test_a_refused_start_never_sends_the_input(fake_raw_docker):
    fake_raw_docker.start_status = 404
    with pytest.raises(EngineError) as e:
        Engine(fake_raw_docker.transport, connect=fake_raw_docker.connect).exec_stdin(
            "c1", ExecCmd.RESET_PASSWORD, b'{"p":"s3cret pass"}\n')
    assert e.value.status == 404 and "s3cret" not in str(e.value) and fake_raw_docker.stdin == b""


def test_an_exec_that_stops_answering_is_an_engine_error_without_the_input(fake_raw_docker):
    fake_raw_docker.hang = True
    with pytest.raises(EngineError) as e:
        Engine(fake_raw_docker.transport, connect=fake_raw_docker.connect).exec_stdin(
            "c1", ExecCmd.RESET_PASSWORD, b'{"p":"s3cret pass"}\n', timeout_s=0.05)
    assert e.value.status == 504 and "s3cret" not in repr(e.value) and e.value.__cause__ is None


def test_no_docker_on_the_socket_is_unreachable_for_an_exec_with_input(fake_docker):
    def refuse():
        raise ConnectionRefusedError("no socket")
    with pytest.raises(DockerUnreachable):
        Engine(fake_docker.transport, connect=refuse).exec_stdin("c1", ExecCmd.RESET_PASSWORD, b"{}\n")


def test_only_the_reset_and_the_key_take_input(fake_docker):
    e = Engine(fake_docker.transport, connect=lambda: socket.socket())
    for cmd in set(ExecCmd) - {ExecCmd.RESET_PASSWORD, ExecCmd.GW_SET_KEY}:
        with pytest.raises(TypeError):
            e.exec_stdin("c1", cmd, b"{}\n")
    with pytest.raises(TypeError):
        e.exec_stdin("c1", ("steward", "reset-password", "--stdin-json"), b"{}\n")
    with pytest.raises(TypeError):
        e.exec_stdin("c1", ExecCmd.RESET_PASSWORD, '{"p": "x"}')
    with pytest.raises(ValueError):
        e.exec_stdin("../c1", ExecCmd.RESET_PASSWORD, b"{}\n")
    assert fake_docker.paths == []


# 3b: a backup run, read from its output

def test_a_backup_run_is_read_from_its_output():
    out = (b"/data/backups/steward-directory-20261120-030000.db\n"
           b"/data/backups/steward-ours-20261120-030000.db\n"
           b"Skipped kit: its key is missing\n")
    assert parse_backup(out) == ("20261120-030000", ["Skipped kit: its key is missing"])
    assert parse_backup(b"/backups/steward-directory-20261120-030000.db\n") == ("20261120-030000", [])
    assert BACKUP_STAMP.pattern == r"steward-directory-(\d{8}-\d{6})\.db$"


@pytest.mark.parametrize("out", [
    b"", b"/data/backups/steward-ours-20261120-030000.db\n",
    b"/b/steward-directory-20261120-030000.db\n/b/steward-directory-20261120-030001.db\n",
    b"\xff\xfe", b"/b/steward-directory-\xd9\xa20261120-030000.db\n"])
def test_a_backup_run_without_exactly_one_stamp_is_a_bad_answer(out):
    with pytest.raises(BadAnswer):
        parse_backup(out)


# Compose

class _Calls(list):
    """Each docker-compose run as (argv, settings), but the check `up` and `run_pull` make first (a `config` of the
    services that will run), which is kept in `checks` and answered with a project that asks for nothing."""

    def __init__(self) -> None:
        super().__init__()
        self.checks: list = []

    def answer(self, argv, kw, code, out, err) -> CompletedProcess:
        if "config" in argv and "*" not in argv:
            self.checks.append((argv, kw))
            return CompletedProcess(argv, 0, '{"services": {}}', "")
        self.append((argv, kw))
        return CompletedProcess(argv, code, out, err)


def _compose(tmp_path, code=0, out="[]", err=""):
    calls = _Calls()
    return Compose(tmp_path, run=lambda argv, **kw: calls.answer(argv, kw, code, out, err)), calls


def test_compose_never_removes_volumes_or_images(tmp_path):
    c, calls = _compose(tmp_path)
    c.up()
    c.stop()
    c.down()
    c.ps()
    assert len(calls) == 4
    for argv, kw in calls:
        assert not {"-v", "--volumes", "--rmi"} & set(argv) and kw["stdin"] is subprocess.DEVNULL and "shell" not in kw


def test_compose_names_the_project_and_both_files_and_runs_only_docker_compose(tmp_path):
    c, calls = _compose(tmp_path)
    c.up()
    c.ps()
    (up, kw), (ps, _) = calls
    head = [COMPOSE, "--project-name", "steward", "--project-directory", str(tmp_path),
            "-f", "compose.yml", "-f", "compose.manager.yml"]
    assert up == [*head, "up", "-d", "--pull", "never", "--no-build"]
    assert ps == [*head, "ps", "--all", "--format", "json"]
    assert COMPOSE == "/usr/local/bin/docker-compose"
    assert set(kw["env"]) == {"PATH", "HOME", "DOCKER_HOST"} and kw["env"]["HOME"] == "/tmp"
    assert kw["env"]["DOCKER_HOST"] == "unix:///var/run/docker.sock"
    assert kw["timeout"] == 600 and kw["capture_output"] is True and kw["cwd"] == tmp_path


def test_up_and_stop_name_each_profile_before_the_verb(tmp_path):
    c, calls = _compose(tmp_path)
    c.up(["domain", "gateway"])
    c.stop(["gateway"])
    (up, _), (stop, _) = calls
    head = [COMPOSE, "--project-name", "steward", "--project-directory", str(tmp_path),
            "-f", "compose.yml", "-f", "compose.manager.yml"]
    assert up == [*head, "--profile", "domain", "--profile", "gateway", "up", "-d", "--pull", "never", "--no-build"]
    assert stop == [*head, "--profile", "gateway", "stop"]


@pytest.mark.parametrize("out, expected", [
    ("[]", []),
    ('[{"Service": "steward", "State": "running"}]', [{"Service": "steward", "State": "running"}]),
    ('{"Service": "steward", "State": "running"}\n{"Service": "proxy", "State": "exited"}\n',
     [{"Service": "steward", "State": "running"}, {"Service": "proxy", "State": "exited"}]),
    ("", []),
])
def test_ps_reads_either_of_composes_json_forms(tmp_path, out, expected):
    c, _ = _compose(tmp_path, out=out)
    assert c.ps() == expected


def test_a_failed_compose_keeps_its_output_for_the_screen_and_out_of_its_message(tmp_path):
    c, _ = _compose(tmp_path, code=1, out="", err="Bind for 127.0.0.1:8420 failed: port is already allocated")
    with pytest.raises(ComposeError) as e:
        c.up()
    assert "port is already allocated" in e.value.output and "port is already allocated" not in str(e.value)


def test_config_reads_every_profiles_services_as_json(tmp_path):
    c, calls = _compose(tmp_path, out='{"name": "steward", "services": {"steward": {"image": "x"}}}\n')
    assert c.config() == {"name": "steward", "services": {"steward": {"image": "x"}}}
    ((argv, kw),) = calls
    head = [COMPOSE, "--project-name", "steward", "--project-directory", str(tmp_path),
            "-f", "compose.yml", "-f", "compose.manager.yml"]
    assert argv == [*head, "--profile", "*", "config", "--format", "json"] and kw["cwd"] == tmp_path


@pytest.mark.parametrize("out", ["[]", "not json", ""])
def test_a_config_that_isnt_one_object_is_a_compose_error_that_says_nothing_of_it(tmp_path, out):
    c, _ = _compose(tmp_path, out=out)
    with pytest.raises(ComposeError) as e:
        c.config()
    assert str(e.value) == "docker-compose failed"


def test_a_compose_that_hangs_or_is_missing_is_a_compose_error(tmp_path):
    def hang(argv, **kw):
        raise subprocess.TimeoutExpired(argv, kw["timeout"], output=b"pulling", stderr=None)

    def missing(argv, **kw):
        raise FileNotFoundError(argv[0])
    for run in (hang, missing):
        with pytest.raises(ComposeError):
            Compose(tmp_path, run=run).up()


def _profiled(tmp_path, profiles):
    calls = _Calls()
    return Compose(tmp_path, run=lambda argv, **kw: calls.answer(argv, kw, 0, "[]", ""), profiles=profiles), calls


def _asking(tmp_path, config: dict, profiles=tuple):
    """A Compose whose `config` answers with `config`; every argv it ran is kept."""
    ran = []

    def run(argv, **kw):
        ran.append(argv)
        return CompletedProcess(argv, 0, json.dumps(config) if "config" in argv else "[]", "")
    return Compose(tmp_path, run=run, profiles=profiles), ran


@pytest.mark.parametrize("asks", [
    {"services": {"tailscale": {"volumes": [{"type": "bind", "source": "{dir}/tailscale/serve.json",
                                             "target": "/config/serve.json"}]}}},
    {"services": {"steward": {"volumes": [{"type": "bind", "source": "/state/steward/x", "target": "/x"}]}}},
    {"services": {"steward": {}}, "configs": {"steward-serve": {"file": "{dir}/tailscale/serve.json"}}},
    {"services": {"steward": {}}, "secrets": {"key": {"file": "{dir}/key"}}}])
def test_up_refuses_a_project_that_asks_for_a_manager_only_path_before_it_starts_anything(tmp_path, asks):
    from steward_manager.project import MODELS
    c, ran = _asking(tmp_path, json.loads(json.dumps(asks).replace("{dir}", str(tmp_path))))
    for start in (c.up, lambda: c.up(["gateway"]), lambda: c.run_pull(MODELS["sorting"]), c.check):
        with pytest.raises(ComposeError) as e:
            start()
        assert e.value.output == MANAGER_ONLY
        assert str(tmp_path) not in e.value.output + str(e.value)
    assert MANAGER_ONLY == "The project asks Docker for a folder only Steward's setup window can see."
    assert len(ran) == 4 and all("config" in argv and not {"up", "run"} & set(argv) for argv in ran)


def test_up_checks_only_the_services_that_will_run(tmp_path):
    """compose.yml's own sidecar binds a file of the project's; with phone access off it never runs, so it is never
    read: the check names the profiles the verb will, and never every profile."""
    from steward_manager.project import MODELS
    c, ran = _asking(tmp_path, {"services": {"steward": {"volumes": [
        {"type": "volume", "source": "steward-data", "target": "/data"},
        {"type": "bind", "source": "/run/desktop/mnt/host/c/Users/alex/Documents/Steward backups",
         "target": "/backups"}]}}, "configs": {"steward-serve": {"content": "{}"}}}, lambda: ("tailscale",))
    c.up()
    c.up(["gateway"])
    c.run_pull(MODELS["sorting"])
    c.check()
    head = [COMPOSE, "--project-name", "steward", "--project-directory", str(tmp_path),
            "-f", "compose.yml", "-f", "compose.manager.yml"]
    config = ["config", "--format", "json"]
    named = ["--profile", "gateway", "--profile", "tailscale"]
    pull = ["--profile", "ollama-pull", "--profile", "tailscale"]
    assert ran == [[*head, *config], [*head, "up", "-d", "--pull", "never", "--no-build"],
                   [*head, *named, *config], [*head, *named, "up", "-d", "--pull", "never", "--no-build"],
                   [*head, *pull, *config],
                   [*head, *pull, "run", "-d", "-T", "--rm", "--pull", "never", "ollama-pull", MODELS["sorting"]],
                   [*head, *config]]
    assert not any("*" in argv for argv in ran)
    assert set(c.resolved()["services"]) == {"steward"}


@pytest.mark.parametrize("out", ["[]", "not json", ""])
def test_a_check_that_cant_read_the_project_starts_nothing(tmp_path, out):
    ran = []

    def run(argv, **kw):
        ran.append(argv)
        return CompletedProcess(argv, 0, out, "")
    with pytest.raises(ComposeError) as e:
        Compose(tmp_path, run=run).up()
    assert len(ran) == 1 and "config" in ran[0] and str(e.value) == "docker-compose failed"


def test_compose_turns_the_profile_on_only_from_the_install_record(tmp_path):
    on = {"now": ()}
    c, calls = _profiled(tmp_path, lambda: on["now"])
    c.up()
    on["now"] = ("tailscale",)
    c.up()
    c.stop()
    c.down()
    on["now"] = ()
    c.up()
    (off, off_kw), (up, up_kw), (_, stop_kw), (_, down_kw), (again, again_kw) = calls
    assert off == up == again                                                     # argv unchanged
    assert "COMPOSE_PROFILES" not in off_kw["env"] and "COMPOSE_PROFILES" not in again_kw["env"]
    for kw in (up_kw, stop_kw, down_kw):
        assert kw["env"] == off_kw["env"] | {"COMPOSE_PROFILES": "tailscale"}     # and nothing else


def test_the_records_profile_stays_on_when_others_are_named(tmp_path):
    """Compose ignores COMPOSE_PROFILES once a --profile is given, so the record's profile is named beside them."""
    c, calls = _profiled(tmp_path, lambda: ("tailscale",))
    c.up(["gateway"])
    c.stop(["gateway", "tailscale"])
    with pytest.raises(ComposeError):
        c.config()                                       # the fake answers "[]"; only its argv is read here
    (up, _), (stop, _), (config, _) = calls
    head = [COMPOSE, "--project-name", "steward", "--project-directory", str(tmp_path),
            "-f", "compose.yml", "-f", "compose.manager.yml"]
    assert up == [*head, "--profile", "gateway", "--profile", "tailscale", "up", "-d", "--pull", "never", "--no-build"]
    assert stop == [*head, "--profile", "gateway", "--profile", "tailscale", "stop"]
    assert config == [*head, "--profile", "*", "config", "--format", "json"]


def test_stopping_the_sidecar_removes_nothing(tmp_path):
    for record in ((), ("tailscale",)):
        c, calls = _profiled(tmp_path, lambda record=record: record)
        c.stop_service("tailscale")
        ((argv, kw),) = calls
        head = [COMPOSE, "--project-name", "steward", "--project-directory", str(tmp_path),
                "-f", "compose.yml", "-f", "compose.manager.yml"]
        assert argv == [*head, "--profile", "tailscale", "stop", "tailscale"]
        assert not {"rm", "down", "-v", "--volumes", "--rmi", "kill"} & set(argv) and kw["stdin"] is subprocess.DEVNULL
    for name in ("steward", "tailscale --volumes", "-v", "", "ollama-pull", "ollama", "gateway-nvidia"):
        with pytest.raises(ValueError):
            c.stop_service(name)
    assert len(calls) == 1


@pytest.mark.parametrize("name, profile", [("gateway", "gateway"), ("ollama-gpu", "ollama-nvidia")])
def test_stopping_the_gateway_or_ollama_names_its_profile_and_removes_nothing(tmp_path, name, profile):
    c, calls = _profiled(tmp_path, lambda: ())
    c.stop_service(name)
    ((argv, kw),) = calls
    head = [COMPOSE, "--project-name", "steward", "--project-directory", str(tmp_path),
            "-f", "compose.yml", "-f", "compose.manager.yml"]
    assert argv == [*head, "--profile", profile, "stop", name]
    assert not {"rm", "down", "-v", "--volumes", "--rmi", "kill"} & set(argv) and kw["stdin"] is subprocess.DEVNULL


@pytest.mark.parametrize("model", ["llama3", "qwen3.5:9b-q4_K_M; rm -rf /", "--privileged", "", "../x",
                                   "qwen3.5:9b-q4_K_M ", "QWEN3.5:9B-Q4_K_M", "sorting", None, 5])
def test_a_pull_takes_only_a_model_this_release_names(tmp_path, model):
    c, calls = _profiled(tmp_path, lambda: ("gateway", "ollama-nvidia"))
    with pytest.raises(ValueError):
        c.run_pull(model)
    assert calls == []


def test_a_pull_runs_the_one_shot_detached_with_no_terminal_and_pulls_nothing(tmp_path):
    from steward_manager.project import MODELS
    head = [COMPOSE, "--project-name", "steward", "--project-directory", str(tmp_path),
            "-f", "compose.yml", "-f", "compose.manager.yml"]
    for model in MODELS.values():
        c, calls = _profiled(tmp_path, lambda: ("gateway", "ollama-nvidia"))
        c.run_pull(model)
        ((argv, kw),) = calls
        assert argv == [*head, "--profile", "ollama-pull", "--profile", "gateway", "--profile", "ollama-nvidia",
                        "run", "-d", "-T", "--rm", "--pull", "never", "ollama-pull", model]
        assert not {"-v", "--volumes", "--rmi", "--build", "--service-ports", "-p", "--publish"} & set(argv)
        assert kw["stdin"] is subprocess.DEVNULL and kw["env"]["COMPOSE_PROFILES"] == "gateway,ollama-nvidia"


def test_the_sidecars_status_is_asked_with_no_settings_and_answers_as_scripted(fake_docker):
    fake_docker.add_container("5" * 64, "ghcr.io/steward-money/steward@sha256:" + "d" * 64)
    fake_docker.add_sidecar()
    fake_docker.ts_status = [tailscale_status("NeedsLogin", name=""), tailscale_status()]
    e = Engine(fake_docker.transport)
    assert ALLOWED_ENV[ExecCmd.TS_STATUS] == frozenset() and ExecCmd.TS_STATUS not in TAKES_INPUT
    with pytest.raises(TypeError):
        e.exec(TAILSCALE_ID, ExecCmd.TS_STATUS, env={"TS_AUTHKEY": "tskey-x"})
    answers = [json.loads(e.exec(TAILSCALE_ID, ExecCmd.TS_STATUS).stdout)["BackendState"] for _ in range(3)]
    assert answers == ["NeedsLogin", "Running", "Running"]          # the last answer repeats
    assert e.exec("5" * 64, ExecCmd.TS_STATUS).code == 126          # Steward's container has no tailscale
    assert TAILSCALE_LOGIN in e.logs(TAILSCALE_ID)
    assert all(x["env"] == [] for x in fake_docker.execs)


# Every container the manager runs without borrowing a container's mounts gets a tmpfs at each path a release image
# declares a VOLUME for, so Docker makes no anonymous volume that removing the container would leave behind (no volume
# is ever removed). Some are given a local image ID, so it is every known path, not only the image's own.

def _creates(fake_docker) -> list[dict]:
    return [b["HostConfig"] for b in fake_docker.bodies("POST", "/containers/create")]


def _covers_every_volume_path(hc: dict) -> bool:
    targets = {m["Target"] for m in hc.get("Mounts", [])}
    return all(p in targets for paths in LOOK_ONLY_VOLUMES.values() for p in paths)


def test_a_probe_leaves_no_anonymous_volume(fake_docker):
    fake_docker.probe_answer = (0, b"{}", b"")
    Engine(fake_docker.transport).probe(IMAGE_ID, ("/bin/true",), gpu=False)
    (hc,) = _creates(fake_docker)
    assert _covers_every_volume_path(hc)
    assert all(m["Type"] == "tmpfs" and set(m) == {"Type", "Target"} for m in hc["Mounts"])


def test_the_folder_probe_leaves_no_anonymous_volume(fake_docker):
    fake_docker.probe_answer = (0, b"", b"")
    Engine(fake_docker.transport).folder_probe(IMAGE_ID, "/home/alex/Steward backups")
    (hc,) = _creates(fake_docker)
    assert _covers_every_volume_path(hc)
    assert [m for m in hc["Mounts"] if m["Type"] != "tmpfs"] == [
        {"Type": "bind", "Source": "/home/alex/Steward backups", "Target": "/backups",
         "BindOptions": {"CreateMountpoint": True}}]


def test_every_run_removed_create_borrows_mounts_or_covers_each_volume_path():
    """A guard on the class: engine.py creates containers only in _look_only, _run_removed and create_window (the kept
    setup window, whose one volume path is bound), and _run_removed passes each create through
    _no_anonymous_volumes."""
    src = (ROOT / "src/steward_manager/engine.py").read_text()
    assert src.count('"/containers/create"') == 3
    body = src.split("    def _run_removed", 1)[1].split("\n    def ", 1)[0]
    assert "_no_anonymous_volumes(" in body


# Project 8: the setup window is a kept container, made from one fixed spec

WINDOW_DIGEST = "sha256:" + "a" * 64


def test_the_window_spec_is_one_fixed_shape():
    from steward_manager.engine import WINDOW_LABEL, WINDOW_NAMES, window_spec
    spec = window_spec(WINDOW_DIGEST, "C:\\Users\\alex\\Documents")
    assert spec == {
        "Image": "ghcr.io/steward-money/steward-manager@" + WINDOW_DIGEST,
        "Env": ["STEWARD_HOST_DOCUMENTS=C:\\Users\\alex\\Documents"],
        "Labels": {"app.stewardmoney.window": "1"},
        "ExposedPorts": {"8425/tcp": {}},
        "Tty": False, "OpenStdin": False, "AttachStdin": False, "AttachStdout": False, "AttachStderr": False,
        "HostConfig": {"Binds": ["/var/run/docker.sock:/var/run/docker.sock", "steward-manager:/state"],
                       "PortBindings": {"8425/tcp": [{"HostIp": "127.0.0.1", "HostPort": "8425"}]},
                       "ReadonlyRootfs": True, "Tmpfs": {"/tmp": ""}, "CapDrop": ["ALL"],
                       "SecurityOpt": ["no-new-privileges"], "RestartPolicy": {"Name": "no"}, "AutoRemove": False}}
    assert window_spec(WINDOW_DIGEST, None)["Env"] == []
    assert WINDOW_LABEL == "app.stewardmoney.window"
    # The label's value is the release the window is of, and that is all a release changes in the spec.
    tagged = window_spec(WINDOW_DIGEST, "C:\\Users\\alex\\Documents", "v0.3.0")
    assert tagged == spec | {"Labels": {"app.stewardmoney.window": "v0.3.0"}}
    for tag in ("0.3.0", "latest", "", "v0.3.0\n", "v0.3.0 --privileged", 3):
        with pytest.raises(ValueError):
            window_spec(WINDOW_DIGEST, None, tag)
    assert WINDOW_NAMES == ("steward-manager", "steward-manager-next", "steward-manager-previous")


def test_the_window_is_kept_and_never_restarts_by_itself():
    """It stays in Docker Desktop's list, stopped, with a play button; only a person starts it again."""
    from steward_manager.engine import window_spec
    host = window_spec(WINDOW_DIGEST, None)["HostConfig"]
    assert host["AutoRemove"] is False and host["RestartPolicy"] == {"Name": "no"}


def test_the_window_publishes_only_on_this_computer_and_mounts_no_steward_data():
    from steward_manager.engine import window_spec
    spec = window_spec(WINDOW_DIGEST, None)
    host = spec["HostConfig"]
    assert [b for (b,) in [v for v in host["PortBindings"].values()]] == [{"HostIp": "127.0.0.1", "HostPort": "8425"}]
    assert not any("/data" in b or "steward-data" in b for b in host["Binds"])
    assert not {"Privileged", "NetworkMode", "PidMode", "CapAdd", "Devices", "VolumesFrom", "Mounts"} & set(host)
    assert not {"Cmd", "Entrypoint", "User"} & set(spec)        # the image's own command: the window, never a launcher


@pytest.mark.parametrize("digest, documents", [
    ("latest", None), ("sha256:" + "a" * 63, None), ("", None), ("a" * 64, None), (WINDOW_DIGEST + "\n", None),
    (None, None), (WINDOW_DIGEST, "x\ny"), (WINDOW_DIGEST, "d" * 401), (WINDOW_DIGEST, ""), (WINDOW_DIGEST, 7)])
def test_a_spec_is_never_made_from_another_digest_or_folder(fake_docker, digest, documents):
    from steward_manager.engine import window_spec
    with pytest.raises(ValueError):
        window_spec(digest, documents)
    with pytest.raises(ValueError):
        Engine(fake_docker.transport).create_window(digest, documents)
    assert fake_docker.requests == []


def test_create_window_makes_it_under_a_window_name_and_never_starts_it(fake_docker):
    from steward_manager.engine import window_spec
    e = Engine(fake_docker.transport)
    first = e.create_window(WINDOW_DIGEST, None)
    second = e.create_window(WINDOW_DIGEST, "/home/alex/Documents", name="steward-manager")
    creates = [r for r in fake_docker.requests if r.method == "POST"]
    assert [dict(r.url.params) for r in creates] == [{"name": "steward-manager-next"}, {"name": "steward-manager"}]
    assert [json.loads(r.content) for r in creates] == [window_spec(WINDOW_DIGEST, None),
                                                       window_spec(WINDOW_DIGEST, "/home/alex/Documents")]
    assert (first, second) == tuple(fake_docker.created) and fake_docker.started == []
    with pytest.raises(EngineError) as taken:
        e.create_window(WINDOW_DIGEST, None, name="steward-manager")
    assert taken.value.status == 409


@pytest.mark.parametrize("name", ["steward", "steward-manager-previous", "steward-manager-x", "../x", "",
                                  "steward-manager\n", None])
def test_a_window_is_only_ever_made_under_its_own_name_or_the_next_ones(fake_docker, name):
    with pytest.raises(ValueError):
        Engine(fake_docker.transport).create_window(WINDOW_DIGEST, None, name=name)
    assert fake_docker.requests == []


def test_removing_a_window_never_forces_and_never_takes_a_volume(fake_docker):
    fake_docker.add_container("w1", "ghcr.io/steward-money/steward-manager@" + WINDOW_DIGEST, state="exited")
    fake_docker.add_container("w2", "ghcr.io/steward-money/steward-manager@" + WINDOW_DIGEST, state="running")
    e = Engine(fake_docker.transport)
    e.remove_window("w1")
    (req,) = fake_docker.requests
    assert (req.method, req.url.path, req.url.query) == ("DELETE", "/v1.44/containers/w1", b"")
    with pytest.raises(EngineError) as running:
        e.remove_window("w2")                       # Docker refuses a running one
    assert running.value.status == 409 and [c["Id"] for c in fake_docker.containers] == ["w2"]
    with pytest.raises(ValueError):
        e.remove_window("../volumes/steward_steward-data")


def test_only_the_window_spec_ever_binds_the_socket_or_publishes_a_port():
    """C1, by reading the source: in the manager's code a port is published only in window_spec, and the socket's
    path is written only where the client connects to it, in the pasted line, and in window_spec's bind."""
    import ast
    src = Path(engine_module.__file__).parent
    found: dict[str, set[str]] = {}
    for path in sorted(src.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        docs = {id(n.body[0].value) for n in ast.walk(tree)
                if isinstance(n, (ast.Module, ast.FunctionDef, ast.ClassDef)) and n.body
                and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs:
                for word in ("docker.sock", "PortBindings", "ExposedPorts", "PublishAllPorts"):
                    if word in node.value:
                        found.setdefault(word, set()).add(path.name)
    assert found == {"docker.sock": {"engine.py", "pasted.py", "compose.py"}, "PortBindings": {"engine.py"},
                     "ExposedPorts": {"engine.py"}}
    tree = ast.parse((src / "engine.py").read_text(encoding="utf-8"))
    uses = {f.name for f in ast.walk(tree) if isinstance(f, ast.FunctionDef)
            for n in ast.walk(f) if (isinstance(n, ast.Name) and n.id == "SOCKET")
            or (isinstance(n, ast.Constant) and n.value in ("PortBindings", "ExposedPorts"))}
    assert uses == {"__init__", "_unix_connect", "window_spec"}


def test_the_socket_is_given_to_the_window_and_the_launcher_and_to_nothing_else():
    """S27, by reading the source. The socket's path is written in three files and means one thing in each: in
    engine.py the client's own connection and window_spec's bind (the window); in pasted.py the launcher's one
    `-v` (the launcher); in compose.py where the compose client, inside the window, finds Docker (DOCKER_HOST, a
    connection, never a mount). No compose file of Steward's mounts it."""
    import ast
    import shlex

    import yaml

    from steward_manager import pasted
    from steward_manager.engine import SOCKET, window_spec
    src = Path(engine_module.__file__).parent
    assert window_spec(WINDOW_DIGEST, None)["HostConfig"]["Binds"][0] == f"{SOCKET}:{SOCKET}"
    for shell in pasted.SOCKET:
        argv = shlex.split(pasted.line(shell, "0.2.0", "a" * 64))
        assert [a for a in argv if "docker.sock" in a] == [f"{pasted.SOCKET[shell]}:/var/run/docker.sock"]
        assert argv[argv.index(f"{pasted.SOCKET[shell]}:/var/run/docker.sock") - 1] == "-v"
        assert argv[-4:] == ["python", "-m", "steward_manager", "launch"]       # the launcher, not the window
    strings = [n.value for n in ast.walk(ast.parse((src / "compose.py").read_text(encoding="utf-8")))
               if isinstance(n, ast.Constant) and isinstance(n.value, str) and "docker.sock" in n.value]
    assert strings == ["unix:///var/run/docker.sock"]
    deploy = Path(__file__).resolve().parents[1] / "deploy"
    files = sorted(deploy.rglob("*.yml")) + sorted(deploy.rglob("*.yaml"))
    assert deploy / "compose.yml" in files
    for path in files:
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.lstrip().startswith("#"):
                assert "docker.sock" not in line and "docker_engine" not in line, path.name
    for name, service in yaml.safe_load((deploy / "compose.yml").read_text(encoding="utf-8"))["services"].items():
        assert "docker.sock" not in json.dumps(service.get("volumes", [])), name


def test_no_other_container_the_manager_makes_has_the_socket_or_a_port(world):
    world.exec_answers[ExecCmd.PATHS] = (0, json.dumps({"data_dir": "/data", "key_path": "/data/steward.key",
                                                        "backups_dir": "/data/backups"}) + "\n")
    run_every_flow(world)
    bodies = world.docker.bodies("POST", "/containers/create")
    assert bodies, "the flows ran"
    for body in bodies:
        said = json.dumps(body)
        assert "docker.sock" not in said and "PortBindings" not in said and "ExposedPorts" not in said


# Project 8: a window is renamed only among its three names

def test_rename_names_a_container_one_of_the_three_window_names(fake_docker):
    fake_docker.add_container("w1", "ghcr.io/steward-money/steward-manager@" + WINDOW_DIGEST, names=("steward-manager",))
    e = Engine(fake_docker.transport)
    for name in ("steward-manager-previous", "steward-manager-next", "steward-manager"):
        assert e.rename("w1", name) is None
    assert [(r.method, r.url.path, dict(r.url.params)) for r in fake_docker.requests] == [
        ("POST", "/v1.44/containers/w1/rename", {"name": n})
        for n in ("steward-manager-previous", "steward-manager-next", "steward-manager")]
    fake_docker.add_container("w2", "ghcr.io/steward-money/steward-manager@" + WINDOW_DIGEST,
                              names=("steward-manager-next",))
    with pytest.raises(EngineError) as taken:
        e.rename("w2", "steward-manager")           # Docker keeps names unique
    assert taken.value.status == 409


@pytest.mark.parametrize("name", ["steward", "steward-manager-x", "../x", "", "steward-manager\n", "steward-steward-1",
                                  None, 7, ["steward-manager"]])
def test_a_container_is_only_ever_renamed_to_one_of_the_three_names(fake_docker, name):
    with pytest.raises(ValueError):
        Engine(fake_docker.transport).rename("w1", name)
    assert fake_docker.requests == []


@pytest.mark.parametrize("container_id", ["../volumes/steward_steward-data", "", "w1/rename?name=x", None])
def test_rename_takes_only_a_docker_id(fake_docker, container_id):
    with pytest.raises(ValueError):
        Engine(fake_docker.transport).rename(container_id, "steward-manager")
    assert fake_docker.requests == []


def test_the_engine_asks_docker_for_these_paths_and_no_other():
    """The manager's rules, by reading the source: every Engine API path the client may ask for. Project 8 added three
    uses (a window created under a name, renamed among its three names, removed once stopped) and no inspect."""
    source = Path(engine_module.__file__).read_text(encoding="utf-8")
    asked = set(re.findall(r'(?:_send|_json)\(\s*"([A-Z]+)",\s*f?"([^"]+)"', source))
    asked |= set(re.findall(r'\.stream\(\s*"([A-Z]+)",\s*API \+ f?"([^"]+)"', source))
    assert asked == {
        ("GET", "/info"), ("GET", "/containers/json"), ("GET", "/volumes"), ("GET", "/containers/{container_id}/logs"),
        ("POST", "/images/create"), ("DELETE", "/images/{ref}"), ("POST", "/containers/{container_id}/exec"),
        ("POST", "/exec/{exec_id}/start"), ("GET", "/exec/{exec_id}/json"), ("POST", "/containers/create"),
        ("DELETE", "/containers/{container_id}"), ("POST", "/containers/{container_id}/rename"),
        ("POST", "/containers/{container_id}/stop"), ("POST", "/containers/{container_id}/start"),
        ("POST", "/containers/{container_id}/wait"), ("GET", "/containers/{container_id}/archive")}
    assert source.count(".request(") == 1 and source.count(".stream(") == 2      # nothing asks around _send


# Project 8: a full disk, and the computer's own free disk

@pytest.mark.parametrize("message, full", [
    ("failed to register layer: write /var/lib/docker/overlay2/x/diff/app: no space left on device", True),
    ("failed to extract layer sha256:1a2b: write /var/lib/containerd/x: No Space Left On Device: unknown", True),
    ("Get https://ghcr.io/v2/: dial tcp: no route to host", False), ("unauthorized", False), ("", False)])
def test_a_full_disk_is_told_from_dockers_own_words(message, full):
    assert no_space(EngineError(500, message)) is full
    assert NO_SPACE == "no space left on device" and not no_space(DockerUnreachable())


def test_a_pull_that_fills_the_disk_ends_with_dockers_words_for_it(fake_docker):
    fake_docker.full_disk()
    with pytest.raises(EngineError) as e:
        Engine(fake_docker.transport).pull("ghcr.io/steward-money/steward", DIGEST, lambda done, total: None)
    assert no_space(e.value) and fake_docker.images == set()


DOCUMENTS = "/run/desktop/mnt/host/c/Users/alex/Documents"


def test_the_free_disk_container_has_no_network_one_read_only_bind_and_is_removed(fake_docker):
    assert Engine(fake_docker.transport).folder_free(IMAGE, DOCUMENTS) == 21_474_836_480
    (body,) = fake_docker.bodies("POST", "/containers/create")
    hc = body["HostConfig"]
    assert [m for m in hc["Mounts"] if m["Type"] == "bind"] == [
        {"Type": "bind", "Source": DOCUMENTS, "Target": "/look", "ReadOnly": True}]
    assert hc["NetworkMode"] == "none" and body["NetworkDisabled"] is True and not hc.get("Binds")
    assert hc["CapDrop"] == ["ALL"] and "CapAdd" not in hc and hc["ReadonlyRootfs"] is True
    assert hc["SecurityOpt"] == ["no-new-privileges:true"] and not hc.get("VolumesFrom")
    assert body["Image"] == IMAGE and body["Cmd"] == ["python", "-c", FREE_SCRIPT] and body["Env"] == []
    assert "User" not in body                       # the image's own user, never root
    assert "docker.sock" not in json.dumps(body) and "PortBindings" not in hc and "ExposedPorts" not in body
    assert "CreateMountpoint" not in json.dumps(body)
    assert fake_docker.removed_containers == [fake_docker.created[-1]] == ["probe1"]


def test_the_free_disk_script_only_reads_the_folder_it_was_shown():
    assert FREE_SCRIPT == "import os;s=os.statvfs('/look');print(s.f_bavail*s.f_frsize)"


@pytest.mark.parametrize("out, code", [(b"", 0), (b"lots\n", 0), (b"-5\n", 0), (b"1" * 16, 0), (b"123\n456\n", 0),
                                       (b"123\n", 1), (b" 123\n", 0), (b"123\n\n", 0), (b"1e9\n", 0),
                                       ("\u0663\u0663\n".encode(), 0), (b"12.5\n", 0)])
def test_a_free_disk_answer_of_another_shape_is_no_figure(fake_docker, out, code):
    fake_docker.free_answer = (code, out, b"")
    assert Engine(fake_docker.transport).folder_free(IMAGE, DOCUMENTS) is None
    assert fake_docker.removed_containers == ["probe1"]


@pytest.mark.parametrize("out, want", [(b"0\n", 0), (b"7", 7), (b"9" * 15 + b"\n", 10**15 - 1)])
def test_a_free_disk_answer_is_its_digits(fake_docker, out, want):
    fake_docker.free_answer = (0, out, b"")
    assert Engine(fake_docker.transport).folder_free(IMAGE, DOCUMENTS) == want


def test_a_folder_that_isnt_there_is_no_figure_and_none_is_made(fake_docker):
    fake_docker.unreachable("/run/desktop/mnt/host/c")
    assert Engine(fake_docker.transport).folder_free(IMAGE, DOCUMENTS) is None
    assert fake_docker.made_in_docker == [] and fake_docker.started == [] and fake_docker.created == []


@pytest.mark.parametrize("step", ["start", "wait", "logs"])
def test_a_free_disk_look_that_fails_is_no_figure_and_is_removed(fake_docker, step):
    fake_docker.fail_on("GET" if step == "logs" else "POST", f"/containers/probe1/{step}", 500, "mount denied")
    assert Engine(fake_docker.transport).folder_free(IMAGE, DOCUMENTS) is None
    assert fake_docker.removed_containers == ["probe1"]


def test_no_docker_is_no_free_disk_figure():
    def refuse(request):
        raise httpx2.ConnectError("no socket", request=request)
    assert Engine(httpx2.MockTransport(refuse)).folder_free(IMAGE, DOCUMENTS) is None


@pytest.mark.parametrize("image, source", [
    ("sha256:" + "a" * 64, DOCUMENTS), ("ghcr.io/steward-money/steward:0.2.0", DOCUMENTS), ("", DOCUMENTS),
    (IMAGE, "Documents"), (IMAGE, "/a/../etc"), (IMAGE, "/a\0b"), (IMAGE, "/" + "x" * 401), (IMAGE, None)])
def test_the_free_disk_look_takes_only_a_pinned_image_and_a_plain_absolute_folder(fake_docker, image, source):
    with pytest.raises(ValueError):
        Engine(fake_docker.transport).folder_free(image, source)
    assert fake_docker.paths == []
