"""The backup folder (simple install 3b): a real folder on the person's computer, bound into Steward at /backups for
backups only. On Windows and Mac the first start makes it in Documents; anywhere, the person can choose another. A
folder is proved writable by Steward's user before Steward is pointed at it. Docker, ghcr.io and compose are the fakes
in tests/manager_fakes.py (`world`)."""
import json
from dataclasses import replace

from steward_manager import targets
import pytest

from steward_manager.backups_folder import NAME, FolderUnusable, documents_problem, place, suggested
from steward_manager.engine import FOLDER_SCRIPT, Container, Engine, Mount
from steward_manager.hostpath import DRIVE_ROOTS, BadFolder
from steward_manager.project import LABEL, PhoneSetting, read_install, write_install, write_project
from steward_manager.start import Starter
from tests.manager_fakes import read_override

DOCUMENTS = "C:\\Users\\alex\\OneDrive\\Documents"
WINDOWS_FOLDER = DOCUMENTS + "\\Steward backups"
ENGINE_FOLDER = "/run/desktop/mnt/host/c/Users/alex/OneDrive/Documents/Steward backups"


def on_windows(world, documents: str | None = DOCUMENTS) -> None:
    world.docker.info.update(KernelVersion="6.6.87.2-microsoft-standard-WSL2", OperatingSystem="Docker Desktop")
    world.deps.host_documents = documents


MAC_DOCUMENTS = "/Users/alex/Documents"


def on_hyper_v(world, documents: str | None = DOCUMENTS) -> None:
    """Docker Desktop on Hyper-V: a Mac's kernel, and a Documents folder on a Windows drive."""
    world.docker.info.update(KernelVersion="6.10.14-linuxkit", OperatingSystem="Docker Desktop")
    world.deps.host_documents = documents


def start(world) -> Starter:
    s = Starter(world.deps, sleep=world.sleep, monotonic=world.clock)
    s.run()
    assert s.progress().error is None
    return s


def probes(world) -> list[dict]:
    """The create bodies of every folder probe Docker was asked for."""
    return [b for b in world.docker.created_bodies.values() if b.get("Cmd") == ["python", "-c", FOLDER_SCRIPT]]


def override(world) -> dict:
    return json.loads((world.state / "steward" / "compose.manager.yml").read_text())["services"]["steward"]


def test_the_first_start_on_windows_makes_the_folder_in_documents_and_says_so(world):
    on_windows(world)
    s = start(world)
    (probe,) = probes(world)
    assert probe["Image"] == f"ghcr.io/steward-money/steward@{world.digest}"
    assert [m.get("Source") for m in probe["HostConfig"]["Mounts"] if m["Type"] != "tmpfs"] == [ENGINE_FOLDER]
    assert world.calls.index("verify") < world.calls.index("write_project")
    steward = override(world)
    assert steward["volumes"] == [{"type": "bind", "source": ENGINE_FOLDER, "target": "/backups"}]
    assert steward["environment"] == {"STEWARD_BACKUP_DIR": "/backups", "STEWARD_BACKUP_DIR_SHOWN": WINDOWS_FOLDER}
    assert s.progress().backups == {"folder": WINDOWS_FOLDER, "problem": None}
    assert read_install(world.state).backup_folder == WINDOWS_FOLDER
    assert NAME == "Steward backups"


def test_on_linux_nothing_is_made_until_a_folder_is_chosen(world):
    world.deps.host_documents = "/home/alex/Documents"
    s = start(world)
    assert probes(world) == [] and world.docker.created == []
    assert set(override(world)) == {"image", "labels"}
    assert s.progress().backups == {"folder": None, "problem": "linux"}
    assert read_install(world.state).backup_folder is None
    r = world.client.get("/api/backups/folder")
    assert r.status_code == 200
    assert r.json() == {"folder": None, "suggested": "/home/alex/Documents/Steward backups", "kind": "linux",
                        "adopted": False}


def test_a_signature_that_fails_proves_no_folder(world):
    on_windows(world)
    world.verify_ok = False
    Starter(world.deps, sleep=world.sleep, monotonic=world.clock).run()
    assert probes(world) == []


def test_no_documents_folder_makes_nothing(world):
    on_windows(world, documents=None)
    s = start(world)
    assert probes(world) == [] and set(override(world)) == {"image", "labels"}
    assert s.progress().backups == {"folder": None, "problem": "no_documents"}


def test_an_unwritable_folder_leaves_backups_in_the_volume_and_says_why(world):
    on_windows(world)
    world.docker.probe_answer = (3, b"", b"")
    s = start(world)
    assert len(probes(world)) == 1
    assert set(override(world)) == {"image", "labels"}
    assert s.progress().backups == {"folder": None, "problem": "unwritable"}
    assert read_install(world.state).backup_folder is None
    assert world.calls.count("up") == 1


def test_a_folder_docker_cant_reach_is_unreachable(world):
    on_windows(world)
    world.docker.fail_on("POST", "/containers/create", 400, "invalid mount config: bind source path does not exist")
    s = start(world)
    assert s.progress().backups == {"folder": None, "problem": "unreachable"}
    assert set(override(world)) == {"image", "labels"}


def test_changing_the_folder_restarts_steward_once_and_moves_nothing(world):
    start(world)
    first = world.client.put("/api/backups/folder", json={"path": "/home/alex/Old backups"},
                             headers=world.write_headers)
    assert first.status_code == 200 and first.json() == {"folder": "/home/alex/Old backups"}
    ups, sent = world.calls.count("up"), len(world.docker.requests)
    r = world.client.put("/api/backups/folder", json={"path": "/home/alex/Steward backups/"},
                         headers=world.write_headers)
    assert r.status_code == 200 and r.json() == {"folder": "/home/alex/Steward backups"}
    assert world.calls.count("up") == ups + 1
    after = world.docker.requests[sent:]
    assert not any(b"Old backups" in q.content for q in after)
    created = [world.docker.created_bodies[i] for i in world.docker.created]
    assert all(b["Cmd"] == ["python", "-c", FOLDER_SCRIPT] for b in created) and len(created) == 2   # no runner
    assert override(world)["volumes"] == [{"type": "bind", "source": "/home/alex/Steward backups",
                                           "target": "/backups"}]
    assert read_install(world.state).backup_folder == "/home/alex/Steward backups"
    assert world.client.get("/api/backups/folder").json()["folder"] == "/home/alex/Steward backups"


def test_a_folder_with_a_dollar_is_proved_bound_and_recorded_as_typed(world):
    start(world)
    folder = "/home/alex/Money $HOME"
    r = world.client.put("/api/backups/folder", json={"path": folder}, headers=world.write_headers)
    assert r.status_code == 200 and r.json() == {"folder": folder}
    assert probes(world)[-1]["HostConfig"]["Mounts"][0]["Source"] == folder     # the Mounts API takes it as it is
    assert override(world)["volumes"][0]["source"] == "/home/alex/Money $$HOME"
    assert override(world)["environment"]["STEWARD_BACKUP_DIR_SHOWN"] == "/home/alex/Money $$HOME"
    assert read_install(world.state).backup_folder == folder
    assert world.client.get("/api/backups/folder").json()["folder"] == folder


def test_changing_the_folder_with_phone_access_on_keeps_the_sidecar_the_managers(world):
    start(world)
    install = read_install(world.state)
    phone = PhoneSetting("https://steward.tail1234.ts.net", "2026-11-25T09:30:00Z")
    write_install(world.state, replace(install, phone=phone))
    write_project(world.state, world.deps.shipped_dir, install.release_tag, install.steward_digest, phone=phone)
    r = world.client.put("/api/backups/folder", json={"path": "/home/alex/Steward backups"},
                         headers=world.write_headers)
    assert r.status_code == 200
    services = read_override(world.state / "steward" / "compose.manager.yml")["services"]
    assert services["tailscale"] == {"labels": {LABEL: "1"}, "volumes": ["tailscale-state:/var/lib/tailscale"],
                                     "configs": [{"source": "steward-serve", "target": "/config/serve.json"}]}
    assert read_install(world.state).phone == phone


def test_a_manager_from_another_release_rewrites_only_the_override(world, tmp_path):
    start(world)
    project = world.state / "steward"
    before = {rel: (project / rel).read_bytes() for rel in ("compose.yml", ".env", "tailscale/serve.json")}
    newer = tmp_path / "newer"
    (newer / "tailscale").mkdir(parents=True)
    (newer / "compose.yml").write_text("# a newer release's compose.yml\n")
    (newer / "tailscale/serve.json").write_text("{}\n")
    world.deps.shipped_dir, world.deps.release_tag = newer, "v0.3.0"
    r = world.client.put("/api/backups/folder", json={"path": "/home/alex/Steward backups"},
                         headers=world.write_headers)
    assert r.status_code == 200
    assert {rel: (project / rel).read_bytes() for rel in before} == before
    assert override(world)["image"].endswith(read_install(world.state).steward_digest)
    assert read_install(world.state).release_tag == "v0.2.0"


def test_with_the_project_gone_nothing_is_recorded(world):
    start(world)
    (world.state / "steward" / "compose.yml").unlink()
    r = world.client.put("/api/backups/folder", json={"path": "/home/alex/Steward backups"},
                         headers=world.write_headers)
    assert (r.status_code, r.json()) == (502, {"error": "compose"})
    assert read_install(world.state).backup_folder is None and world.calls.count("up") == 1


def test_a_folder_it_refuses_or_cant_write_changes_nothing(world):
    start(world)
    before = (world.state / "steward" / "compose.manager.yml").read_bytes()
    for path, code in (("Steward backups", "relative"), ("/etc/steward", "system")):
        r = world.client.put("/api/backups/folder", json={"path": path}, headers=world.write_headers)
        assert (r.status_code, r.json()) == (422, {"error": code})
    world.docker.probe_answer = (3, b"", b"")
    r = world.client.put("/api/backups/folder", json={"path": "/home/alex/Steward backups"},
                         headers=world.write_headers)
    assert (r.status_code, r.json()) == (422, {"error": "unwritable"})
    world.docker.probe_answer = (1, b"", b"")
    r = world.client.put("/api/backups/folder", json={"path": "/home/alex/Steward backups"},
                         headers=world.write_headers)
    assert (r.status_code, r.json()) == (422, {"error": "unreachable"})
    assert (world.state / "steward" / "compose.manager.yml").read_bytes() == before
    assert world.calls.count("up") == 1 and read_install(world.state).backup_folder is None


def test_a_folder_under_state_is_refused_when_it_is_chosen_not_at_every_start_after(world):
    """On Linux a folder at /state/steward-backups used to pass, be recorded, and then have every start refused as a
    path only the setup window has. It is refused here, with its own words, and nothing is recorded or probed. (A
    folder of another computer's backups goes through the same check_folder.)"""
    route = "/api/backups/folder"
    start(world)
    before = (world.state / "steward" / "compose.manager.yml").read_bytes()
    asked = len(world.docker.created)
    for path in ("/state/steward-backups", "/state", "//state/x"):
        r = world.client.put(route, json={"path": path}, headers=world.write_headers)
        assert r.status_code == 422 and r.json()["error"] in ("window", "chars"), path
    r = world.client.put(route, json={"path": "/state/steward-backups"}, headers=world.write_headers)
    assert (r.status_code, r.json()) == (422, {"error": "window"})
    install = read_install(world.state)
    assert install.backup_folder is None and install.restore_from is None
    assert (world.state / "steward" / "compose.manager.yml").read_bytes() == before
    assert len(world.docker.created) == asked and world.calls.count("up") == 1
    world.deps.compose.up()                     # and the project still starts


def test_a_body_of_another_shape_is_refused(world):
    start(world)
    for body in ({}, {"path": 5}, {"path": "/home/alex/x", "more": 1}, {"path": "/home/" + "a" * 2000}):
        r = world.client.put("/api/backups/folder", json=body, headers=world.write_headers)
        assert r.status_code == 422 and "/home/" not in r.text


def test_with_no_install_there_is_nothing_to_point(world):
    r = world.client.put("/api/backups/folder", json={"path": "/home/alex/Steward backups"},
                         headers=world.write_headers)
    assert (r.status_code, r.json()) == (409, {"error": "not_installed"})
    assert probes(world) == []


def test_an_adopted_installs_folder_is_not_changed_here(world, monkeypatch):
    world.steward_up()
    c = Container(id="a" * 64, image="ghcr.io/steward-money/steward:0.1.2", labels={}, state="running",
                  name="steward-steward-1", mounts=(), image_id="sha256:" + "6" * 64)
    monkeypatch.setattr(targets, "current", lambda deps: targets.Target(kind="adopted", container=c, paths=None,
                                                                        caps=frozenset()))
    r = world.client.put("/api/backups/folder", json={"path": "/home/alex/Steward backups"},
                         headers=world.write_headers)
    assert (r.status_code, r.json()) == (409, {"error": "adopted"})
    assert probes(world) == [] and "up" not in world.calls and not (world.state / "steward").exists()
    assert world.client.get("/api/backups/folder").json()["adopted"] is True


def test_an_adopted_installs_folder_is_shown_where_its_compose_file_binds_it(world, monkeypatch):
    on_windows(world)
    bind = Mount(type="bind", name=None, source="/run/desktop/mnt/host/d/Steward/backups", destination="/backups")
    c = Container(id="a" * 64, image="ghcr.io/steward-money/steward:0.2.0", labels={}, state="running",
                  name="steward-steward-1", mounts=(bind,), image_id="sha256:" + "6" * 64)
    paths = targets.Paths(data_dir="/data", key_path="/data/steward.key", backups_dir="/backups")
    monkeypatch.setattr(targets, "current", lambda deps: targets.Target(kind="adopted", container=c, paths=paths,
                                                                        caps=frozenset()))
    assert world.client.get("/api/backups/folder").json() == {
        "folder": "D:\\Steward\\backups", "suggested": WINDOWS_FOLDER, "kind": "windows", "adopted": True}


def test_the_documents_folder_comes_from_the_line_and_only_in_its_shape():
    from steward_manager.server import host_documents
    assert host_documents({"STEWARD_HOST_DOCUMENTS": DOCUMENTS}) == DOCUMENTS
    for value in ("", "a" * 401, "C:\\Users\\alex\nDocuments"):
        assert host_documents({"STEWARD_HOST_DOCUMENTS": value}) is None
    assert host_documents({}) is None


def test_a_documents_folder_steward_cant_use_suggests_nothing():
    assert suggested("C:\\Users\\alex\\Documents\\", "windows") == WINDOWS_FOLDER.replace("OneDrive\\", "")
    assert suggested("/Users/alex/Documents", "mac") == "/Users/alex/Documents/Steward backups"
    for documents, kind in (("C:\\Windows", "windows"), ("Documents", "windows"), ("/opt", "mac"), (None, "linux")):
        assert suggested(documents, kind) is None


def test_a_start_from_the_record_proves_no_folder_again(world):
    on_windows(world)
    start(world)
    again = start(world)
    assert len(probes(world)) == 1 and again.progress().backups is None
    assert read_install(world.state).backup_folder == WINDOWS_FOLDER


def test_the_progress_screen_reads_the_folder(world):
    on_windows(world)
    world.client.app.state.starter.run()         # Steward answers its first health check: nothing waits
    assert world.client.get("/api/progress").json()["backups"] == {"folder": WINDOWS_FOLDER, "problem": None}


# A Documents folder the line couldn't fill in, and Docker Desktop on Hyper-V

IMAGE = "ghcr.io/steward-money/steward@sha256:" + "a" * 64
PLAIN = "C:\\Users\\alex\\Documents\\Steward backups"
PLAIN_WSL = "/run/desktop/mnt/host/c/Users/alex/Documents/Steward backups"
PLAIN_HYPERV = "/host_mnt/c/Users/alex/Documents/Steward backups"


@pytest.mark.parametrize("raw, problem", [
    (None, "no_documents"), ("", "no_documents"), ("d" * 401, "no_documents"),
    ("$([Environment]::GetFolderPath('MyDocuments'))", "command_prompt"), ("%USERPROFILE%\\Documents", "command_prompt"),
    ("$HOME/Documents", "command_prompt"), ("C:\\Users\\alex\\[Environment]", "command_prompt"),
    ("C:\\Users\\alex\\Documents", None), ("/Users/alex/Documents", None), ("d" * 400, None),
    ("C:\\Users\\$(alex)\\Documents", None)])
def test_a_documents_folder_no_shell_filled_in_is_named_for_what_it_is(raw, problem):
    assert documents_problem(raw) == problem


def binds(fake_docker) -> list[dict]:
    return [m for b in fake_docker.created_bodies.values() for m in b["HostConfig"]["Mounts"] if m["Type"] == "bind"]


def sources(fake_docker) -> list[str]:
    """The folder each probe bound: the one mount that makes a folder that isn't there."""
    return [m["Source"] for m in binds(fake_docker) if m.get("BindOptions") == {"CreateMountpoint": True}]


def drives_asked(fake_docker) -> list[str]:
    """Each drive Docker was asked whether it has: a read-only bind that makes nothing, in a container never started."""
    return [m["Source"] for m in binds(fake_docker) if "BindOptions" not in m]


def test_the_first_root_that_works_is_the_one_used(fake_docker):
    engine = Engine(transport=fake_docker.transport)
    assert place(engine, IMAGE, PLAIN, "windows", DRIVE_ROOTS) == (PLAIN_WSL, "/run/desktop/mnt/host")
    assert sources(fake_docker) == [PLAIN_WSL]


def test_the_second_root_is_tried_when_docker_cant_bind_the_first(fake_docker):
    fake_docker.unreachable("/run/desktop/mnt/host/c")
    engine = Engine(transport=fake_docker.transport)
    assert place(engine, IMAGE, PLAIN, "windows", DRIVE_ROOTS) == (PLAIN_HYPERV, "/host_mnt")
    assert sources(fake_docker) == [PLAIN_HYPERV]       # the first root was never proved: the drive isn't under it


def test_a_root_without_the_drive_is_never_proved_so_no_folder_is_made_inside_docker(fake_docker):
    """The probe binds with CreateMountpoint, so Docker makes a folder that isn't there and the probe passes: under a
    root the drives aren't at, copies would stay inside Docker while Steward named a folder on the C: drive. The drive
    is asked for first, with a bind that makes nothing."""
    fake_docker.unreachable("/run/desktop/mnt/host")
    engine = Engine(transport=fake_docker.transport)
    assert engine.folder_probe(IMAGE, PLAIN_WSL).code == 0          # what the probe alone says of a missing drive
    assert fake_docker.made_in_docker == [PLAIN_WSL]
    fake_docker.made_in_docker.clear()
    fake_docker.created_bodies.clear()
    assert place(engine, IMAGE, PLAIN, "windows", DRIVE_ROOTS) == (PLAIN_HYPERV, "/host_mnt")
    assert fake_docker.made_in_docker == [] and sources(fake_docker) == [PLAIN_HYPERV]
    assert drives_asked(fake_docker) == ["/host_mnt/c"]             # the first root's create was refused
    assert all(m["ReadOnly"] is True for m in binds(fake_docker) if "BindOptions" not in m)
    assert fake_docker.started == ["probe1", fake_docker.created[-1]]       # only the probes ever ran
    assert set(fake_docker.created) == set(fake_docker.removed_containers)


def test_the_drive_asked_for_is_the_folders_own(fake_docker):
    fake_docker.unreachable("/run/desktop/mnt/host/d")
    fake_docker.unreachable("/host_mnt/c")
    engine = Engine(transport=fake_docker.transport)
    assert place(engine, IMAGE, "D:\\Steward backups", "windows", DRIVE_ROOTS) == (
        "/host_mnt/d/Steward backups", "/host_mnt")
    assert place(engine, IMAGE, PLAIN, "windows", DRIVE_ROOTS) == (PLAIN_WSL, "/run/desktop/mnt/host")
    assert fake_docker.made_in_docker == []


def test_a_drive_docker_cant_be_asked_about_counts_as_not_there(fake_docker):
    fake_docker.fail_on("POST", "/containers/create", 500, "no")
    engine = Engine(transport=fake_docker.transport)
    with pytest.raises(FolderUnusable) as e:
        place(engine, IMAGE, PLAIN, "windows", DRIVE_ROOTS)
    assert e.value.code == "unreachable" and fake_docker.created == []


def test_wsl_is_never_tried_under_the_other_root(fake_docker):
    fake_docker.unbindable(PLAIN_WSL)
    engine = Engine(transport=fake_docker.transport)
    with pytest.raises(FolderUnusable) as e:
        place(engine, IMAGE, PLAIN, "windows", DRIVE_ROOTS[:1])
    assert e.value.code == "unreachable" and sources(fake_docker) == [PLAIN_WSL]
    assert drives_asked(fake_docker) == ["/run/desktop/mnt/host/c"]     # one root: the drive is asked for all the same


@pytest.mark.parametrize("missing", ["/run/desktop/mnt/host/e", "/run/desktop/mnt/host"])
def test_with_one_root_a_drive_docker_doesnt_have_is_never_proved(fake_docker, missing):
    """Docker Desktop on WSL 2 names one root. A drive Docker doesn't have under it (plugged in after Docker started,
    a mapped drive, a mistyped letter) must not be made inside Docker by the probe and called the person's folder."""
    fake_docker.unreachable(missing)
    engine = Engine(transport=fake_docker.transport)
    with pytest.raises(FolderUnusable) as e:
        place(engine, IMAGE, "E:\\Steward backups", "windows", DRIVE_ROOTS[:1])
    assert e.value.code == "unreachable"
    assert fake_docker.made_in_docker == [] and sources(fake_docker) == []
    assert fake_docker.started == [] and fake_docker.created == []      # the drive look's create was refused


def test_with_one_root_changing_to_a_missing_drive_changes_nothing(world):
    on_windows(world)
    start(world)
    world.docker.unreachable("/run/desktop/mnt/host/e")
    r = world.client.put("/api/backups/folder", json={"path": "E:\\Steward backups"}, headers=world.write_headers)
    assert r.status_code != 200
    assert read_install(world.state).backup_folder == WINDOWS_FOLDER and world.docker.made_in_docker == []


def test_when_neither_root_works_the_last_reason_is_given(fake_docker):
    fake_docker.unreachable("/run/desktop/mnt/host")
    fake_docker.unreachable("/host_mnt")
    engine = Engine(transport=fake_docker.transport)
    with pytest.raises(FolderUnusable) as e:
        place(engine, IMAGE, PLAIN, "windows", DRIVE_ROOTS)
    assert e.value.code == "unreachable"
    assert fake_docker.made_in_docker == [] and fake_docker.created == []       # the drive is under neither
    both = type(fake_docker)()                          # the drive is under both, and Docker can make the folder in neither
    both.unbindable(PLAIN_WSL)
    both.unbindable(PLAIN_HYPERV)
    with pytest.raises(FolderUnusable) as e:
        place(Engine(transport=both.transport), IMAGE, PLAIN, "windows", DRIVE_ROOTS)
    assert e.value.code == "unreachable" and sources(both) == [PLAIN_WSL, PLAIN_HYPERV]
    other = type(fake_docker)()
    other.unreachable("/run/desktop/mnt/host")
    other.probe_answer = (3, b"", b"")
    with pytest.raises(FolderUnusable) as e:
        place(Engine(transport=other.transport), IMAGE, PLAIN, "windows", DRIVE_ROOTS)
    assert e.value.code == "unwritable" and sources(other) == [PLAIN_HYPERV]


def test_a_folder_the_rules_refuse_is_proved_under_no_root(fake_docker):
    engine = Engine(transport=fake_docker.transport)
    for path, code in (("C:\\Windows\\Steward", "system"), ("/c/Users/alex/Documents", "relative"),
                       ("\\\\server\\share\\Documents", "unc")):
        with pytest.raises(BadFolder) as e:
            place(engine, IMAGE, path, "windows", DRIVE_ROOTS)
        assert e.value.code == code
    with pytest.raises(BadFolder) as e:
        place(engine, IMAGE, "C:\\Users\\alex\\Steward\\backups", "windows", DRIVE_ROOTS,
              data_sources=["/host_mnt/c/Users/alex/Steward"])
    assert e.value.code == "data" and fake_docker.created == []


def test_a_mac_and_linux_use_the_path_as_it_is_under_no_root(fake_docker):
    engine = Engine(transport=fake_docker.transport)
    assert place(engine, IMAGE, "/Users/alex/Documents/Steward backups", "mac", ()) == (
        "/Users/alex/Documents/Steward backups", "")
    assert place(engine, IMAGE, "/home/alex/Steward backups/", "linux", ()) == ("/home/alex/Steward backups", "")


def test_changing_the_folder_records_the_root_and_later_writes_bind_under_it(world):
    on_hyper_v(world, documents=None)                   # the first start makes no folder: nothing says it is Windows
    start(world)
    assert read_install(world.state).backup_folder is None
    world.deps.host_documents = DOCUMENTS
    world.docker.unreachable("/run/desktop/mnt/host")
    r = world.client.put("/api/backups/folder", json={"path": "D:\\Steward backups"}, headers=world.write_headers)
    assert r.status_code == 200 and r.json() == {"folder": "D:\\Steward backups"}
    install = read_install(world.state)
    assert (install.backup_folder, install.drive_root) == ("D:\\Steward backups", "/host_mnt")
    assert override(world)["volumes"] == [{"type": "bind", "source": "/host_mnt/d/Steward backups",
                                           "target": "/backups"}]
    assert world.docker.made_in_docker == []
    assert override(world)["environment"]["STEWARD_BACKUP_DIR_SHOWN"] == "D:\\Steward backups"
    # A later write of the project from the record (phone access, an update's way back) binds under the same root.
    from steward_manager.runs import folders
    assert folders(world.deps, install) == (("/host_mnt/d/Steward backups", "D:\\Steward backups"), None)
    # A window opened again from Command Prompt has no Documents folder to tell Windows by: the record's root does.
    world.deps.host_documents = "$([Environment]::GetFolderPath('MyDocuments'))"
    assert folders(world.deps, install) == (("/host_mnt/d/Steward backups", "D:\\Steward backups"), None)
    world.deps.host_documents = DOCUMENTS
    assert world.client.get("/api/backups/folder").json() == {
        "folder": "D:\\Steward backups", "suggested": WINDOWS_FOLDER, "kind": "windows", "adopted": False}


# Windows on Hyper-V with the line pasted into Command Prompt: the kernel is a Mac's and no shell named Documents

UNFILLED = "$([Environment]::GetFolderPath('MyDocuments'))"


def from_command_prompt(world) -> None:
    on_hyper_v(world, documents=UNFILLED)
    world.deps.documents_raw = UNFILLED


def test_from_command_prompt_on_hyper_v_a_mac_style_folder_is_never_made_inside_docker(world):
    """It was read as a Mac: /Users/alex/x passed, Docker made it inside its own VM, and Steward said Done."""
    from_command_prompt(world)
    s = start(world)
    assert s.progress().backups == {"folder": None, "problem": "command_prompt"}
    before = (world.state / "steward" / "compose.manager.yml").read_bytes()
    made = len(world.docker.created)
    for path in ("/Users/alex/x", "/Users/alex/Documents/Steward backups", "/tmp/x", "Steward backups"):
        r = world.client.put("/api/backups/folder", json={"path": path}, headers=world.write_headers)
        assert (r.status_code, r.json()) == (422, {"error": "unproven"}), path
    assert len(world.docker.created) == made and world.docker.made_in_docker == []    # nothing was even probed
    assert read_install(world.state).backup_folder is None
    assert (world.state / "steward" / "compose.manager.yml").read_bytes() == before
    assert world.client.get("/api/backups/folder").json() == {
        "folder": None, "suggested": None, "kind": "unknown", "adopted": False}


@pytest.mark.parametrize("there, root", [("/host_mnt", "/host_mnt"), ("/run/desktop/mnt/host", "/run/desktop/mnt/host")])
def test_from_command_prompt_on_hyper_v_a_windows_folder_is_used_once_its_drive_is_proved(world, there, root):
    from_command_prompt(world)
    start(world)
    for other in DRIVE_ROOTS:
        if other != there:
            world.docker.unreachable(other)
    r = world.client.put("/api/backups/folder", json={"path": "C:\\Users\\alex\\Backups"},
                         headers=world.write_headers)
    assert (r.status_code, r.json()) == (200, {"folder": "C:\\Users\\alex\\Backups"})
    install = read_install(world.state)
    assert (install.backup_folder, install.drive_root) == ("C:\\Users\\alex\\Backups", root)
    assert override(world)["volumes"] == [{"type": "bind", "source": f"{root}/c/Users/alex/Backups",
                                           "target": "/backups"}]
    assert world.docker.made_in_docker == []
    # Proved under a root: a later start binds it again, whatever the window is told of Documents.
    assert start(world).progress().backups is None and read_install(world.state) == install


def test_from_command_prompt_on_hyper_v_a_drive_docker_doesnt_have_is_refused_and_nothing_is_made(world):
    from_command_prompt(world)
    start(world)
    for root in DRIVE_ROOTS:
        world.docker.unreachable(root)
    r = world.client.put("/api/backups/folder", json={"path": "E:\\Backups"}, headers=world.write_headers)
    assert (r.status_code, r.json()) == (422, {"error": "unreachable"})
    assert world.docker.made_in_docker == [] and read_install(world.state).backup_folder is None


def test_a_folder_recorded_while_the_computer_was_read_as_a_mac_is_proved_again_at_start(world):
    """An install from before this: on Hyper-V from Command Prompt, /Users/alex/x was recorded and bound, a folder
    inside Docker's VM. Whatever writes the project meanwhile reads the record as it is; Start asks for proof, finds
    none, stops binding the folder and says so, so Steward and the window both say backups need a folder."""
    from steward_manager.runs import bound, folders
    on_hyper_v(world, documents=MAC_DOCUMENTS)          # as it was read then: a Mac
    start(world)
    r = world.client.put("/api/backups/folder", json={"path": "/Users/alex/x"}, headers=world.write_headers)
    assert r.status_code == 200 and read_install(world.state).drive_root is None
    assert override(world)["volumes"] == [{"type": "bind", "source": "/Users/alex/x", "target": "/backups"}]
    from_command_prompt(world)                          # this window knows better: it can't tell
    install = read_install(world.state)
    info = world.deps.engine.info()
    assert folders(world.deps, install) == (("/Users/alex/x", "/Users/alex/x"), None)
    with pytest.raises(BadFolder) as e:
        bound(install, info, UNFILLED, proven=True)
    assert e.value.code == "unproven"
    world.compose.stop()
    again = start(world)
    assert again.progress().backups == {"folder": None, "problem": "unproven"}
    install = read_install(world.state)
    assert (install.backup_folder, install.drive_root) == (None, None)
    assert "volumes" not in override(world) and "environment" not in override(world)
    assert world.docker.made_in_docker == []
    # And said once: the next start has nothing left to prove.
    world.compose.stop()
    assert start(world).progress().backups is None


def test_a_folder_of_another_computers_backups_recorded_that_way_is_dropped_at_start_too(world):
    on_hyper_v(world, documents=MAC_DOCUMENTS)
    start(world)
    install = read_install(world.state)
    write_install(world.state, replace(install, restore_from="/Users/alex/old-backups"))
    from_command_prompt(world)
    world.compose.stop()
    start(world)
    assert read_install(world.state).restore_from is None and "volumes" not in override(world)


def test_a_proved_folder_is_never_dropped_at_start(world):
    """On a Mac, on Linux, on Windows under WSL 2, and on Hyper-V with a folder recorded under its root: Start asks
    for proof and has it, and nothing changes."""
    from steward_manager.runs import bound
    from steward_manager.engine import EngineInfo
    mac = EngineInfo(8, 2**34, "arm64", "6.10.14-linuxkit", True)
    linux = EngineInfo(8, 2**34, "x86_64", "6.8.0-generic", False)
    record = read_install  # noqa: F841
    from steward_manager.project import Install
    made = "2026-11-25T09:00:00Z"
    base = Install("v0.2.0", "sha256:" + "a" * 64, made, made)
    assert bound(replace(base, backup_folder="/Users/alex/x"), mac, "/Users/alex/Documents", proven=True) == (
        ("/Users/alex/x", "/Users/alex/x"), None)
    for nothing_says_a_mac in (None, "", "/home/alex/Documents", "/c/Users/alex/Documents"):
        with pytest.raises(BadFolder) as e:
            bound(replace(base, backup_folder="/Users/alex/x"), mac, nothing_says_a_mac, proven=True)
        assert e.value.code == "unproven"
    assert bound(replace(base, backup_folder="/home/alex/x"), linux, UNFILLED, proven=True)[0] is not None
    proved = replace(base, backup_folder="D:\\Backups", drive_root="/host_mnt")
    assert bound(proved, mac, UNFILLED, proven=True) == (("/host_mnt/d/Backups", "D:\\Backups"), None)
    with pytest.raises(BadFolder):
        bound(replace(base, backup_folder="D:\\Backups"), mac, UNFILLED, proven=True)     # under no root it was proved at
    with pytest.raises(BadFolder):
        bound(replace(base, restore_from="/Users/alex/old"), mac, UNFILLED, proven=True)


def test_changing_the_folder_on_linux_records_no_root(world):
    start(world)
    world.client.put("/api/backups/folder", json={"path": "/home/alex/Steward backups"}, headers=world.write_headers)
    assert read_install(world.state).drive_root is None
    assert json.loads((world.state / "install.json").read_text())["drive_root"] is None


def test_the_first_start_on_wsl_records_its_root(world):
    on_windows(world)
    start(world)
    assert read_install(world.state).drive_root == "/run/desktop/mnt/host"
