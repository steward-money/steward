"""The update on a button (simple install 3b, Decisions 3, 5, 15, 16): the new release's images verified by digest and
downloaded, Steward stopped and its books backed up, the projects switched, and everything put back when the new
Steward doesn't answer. A journal in the manager's volume takes a cut-off update to all-old or all-new. Docker, ghcr.io,
compose and cosign are the fakes in tests/manager_fakes.py; UpdateWorld names each step in `calls`."""
import contextlib
import json
import re
from dataclasses import replace
from pathlib import Path

import httpx2
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from steward_manager import update  # noqa: F401  (the module the world patches)
from steward_manager.compose import ComposeError
from steward_manager.engine import Container, EngineError
from steward_manager.project import LABEL, pinned_ollama, pinned_tailscale, profiles, read_install
from steward_manager.runs import Unfinished
from steward_manager.update import (JOURNAL_FILE, RELEASE_SERVICES, SHIPPED_NAMES, UPDATE_WAIT_S, NotOffered,
                                    UnsafeProject, Updater, check_project, unfinished)
from tests.manager_fakes import (STEWARD_ID, Crash, FakeUvicorn, UpdateWorld, project_config, read_override,
                                 write_old_override)
from tests.waiting import wait_until

HAPPY = ["healthy", "resolve:steward-manager", "verify:steward-manager:v0.3.0", "pull:steward-manager", "read_files",
         "resolve:steward", "verify:steward:v0.3.0", "pull:steward", "config", "stop", "run_once:BACKUP:old",
         "switch", "up", "healthy", "remove_image:steward"]


@pytest.fixture
def world(tmp_path, monkeypatch) -> UpdateWorld:
    w = UpdateWorld(tmp_path)
    w.record_update(monkeypatch)
    return w


@pytest.fixture
def world_factory(tmp_path_factory, monkeypatch):
    def make() -> UpdateWorld:
        w = UpdateWorld(tmp_path_factory.mktemp("world"))
        w.record_update(monkeypatch)
        return w
    return make


def updater(world: UpdateWorld) -> Updater:
    return Updater(world.deps, sleep=world.sleep, monotonic=world.clock)


def nothing_changed(world: UpdateWorld) -> None:
    assert "stop" not in world.calls and "switch" not in world.calls and "up" not in world.calls
    assert world.project_digest() == world.old_digest and read_install(world.state).release_tag == "v0.2.0"
    assert not (world.state / "steward.next").exists() and not (world.state / "release").exists()
    assert world.journal()["phase"] == "abandoned"


# The update

def test_an_update_verifies_downloads_backs_up_the_stopped_books_then_switches(world):
    world.offer("0.3.0")
    Updater(world.deps).run("0.3.0")
    assert world.calls == HAPPY
    install = read_install(world.state)
    assert install.release_tag == "v0.3.0" and install.steward_digest == world.new_digest
    assert world.project_digest() == world.new_digest and world.journal()["phase"] == "done"
    assert world.verified[0] == ("ghcr.io/steward-money/steward-manager", world.manager_digest("0.3.0"), "v0.3.0")
    # The new project is the release's own compose.yml, read from its signed manager image, beside the new digest.
    shipped = (world.deps.shipped_dir / "compose.yml").read_bytes()
    assert (world.state / "steward" / "compose.yml").read_bytes() == shipped
    assert "STEWARD_VERSION=0.3.0" in (world.state / "steward" / ".env").read_text()
    assert not (world.state / "steward.previous").exists() and not (world.state / "steward.next").exists()
    assert not (world.state / "release" / "v0.3.0").exists()


def test_the_backup_runs_on_the_stopped_stewards_image_with_its_mounts_and_paths_only(world):
    world.offer()
    updater(world).run("0.3.0")
    (backup,) = world.runner_calls("BACKUP")
    assert backup.image == "old" and backup.volumes_from == "5" * 64
    assert backup.env == {"STEWARD_DATA_DIR": "/data", "STEWARD_KEY_FILE": "/data/steward.key",
                          "STEWARD_BACKUP_DIR": "/data/backups"}
    assert world.journal()["backup_stamp"] == world.stamp_made_after("stop")


def test_the_new_project_keeps_the_backup_folder(world):
    from steward_manager.project import write_install, write_override
    install = read_install(world.state)
    folder = "/home/alex/Steward backups"
    write_override(world.state, install.steward_digest, backups=(folder, folder))
    from dataclasses import replace
    write_install(world.state, replace(install, backup_folder=folder))
    world.offer()
    updater(world).run("0.3.0")
    steward = json.loads((world.state / "steward" / "compose.manager.yml").read_text())["services"]["steward"]
    assert steward["volumes"] == [{"type": "bind", "source": folder, "target": "/backups"}]
    assert world.runner_calls("BACKUP")[0].env["STEWARD_BACKUP_DIR"] == "/backups"
    assert read_install(world.state).backup_folder == folder


def test_the_new_project_keeps_the_restore_folder(world):
    from dataclasses import replace

    from steward_manager.project import write_install, write_override
    install = read_install(world.state)
    folder = "/home/alex/Old backups"
    write_override(world.state, install.steward_digest, restore_from=(folder, folder))
    write_install(world.state, replace(install, restore_from=folder))
    world.offer()
    updater(world).run("0.3.0")
    steward = json.loads((world.state / "steward" / "compose.manager.yml").read_text())["services"]["steward"]
    assert steward["volumes"] == [{"type": "bind", "source": folder, "target": "/restore-from", "read_only": True}]
    assert steward["environment"] == {"STEWARD_RESTORE_FROM": "/restore-from", "STEWARD_RESTORE_FROM_SHOWN": folder}
    assert read_install(world.state).restore_from == folder


def test_done_offers_the_next_releases_line_pinned_to_the_digest_it_verified(world):
    world.offer()
    u = updater(world)
    u.run("0.3.0")
    p = u.progress()
    assert p["phase"] == "done" and p["from"] == "0.2.0" and p["to"] == "0.3.0" and p["error"] is None
    pin = f"ghcr.io/steward-money/steward-manager:0.3.0@{world.manager_digest('0.3.0')}"
    assert p["next_line"].endswith(f" {pin} python -m steward_manager launch")
    assert p["next_line"].startswith("docker run --rm ") and "/var/run/docker.sock:" in p["next_line"]
    assert f" -e STEWARD_WINDOW_DIGEST={world.manager_digest('0.3.0')} " in p["next_line"]
    assert p["download"][0] == p["download"][1] > 0
    # A window opened later reads the same from the journal.
    assert Updater(world.deps).progress()["next_line"] == p["next_line"]


def test_from_command_prompt_on_hyper_v_the_next_line_is_powershells_never_a_macs(world):
    """A Mac's kernel and a Documents folder no shell filled in: only Command Prompt, on Windows, leaves it so."""
    world.docker.info.update(KernelVersion="6.10.14-linuxkit", OperatingSystem="Docker Desktop")
    world.deps.host_documents = "$([Environment]::GetFolderPath('MyDocuments'))"
    world.offer()
    u = updater(world)
    u.run("0.3.0")
    assert "//var/run/docker.sock" in u.progress()["next_line"] and "$HOME" not in u.progress()["next_line"]


def test_on_windows_the_next_line_is_powershells(world):
    world.docker.info.update(KernelVersion="6.6.87.2-microsoft-standard-WSL2", OperatingSystem="Docker Desktop")
    world.offer()
    u = updater(world)
    u.run("0.3.0")
    assert "//var/run/docker.sock" in u.progress()["next_line"]


# Putting everything back

def test_a_new_steward_that_never_answers_is_rolled_back_to_the_copy_made_after_it_stopped(world):
    world.offer("0.3.0")
    world.new_steward_healthy = False
    Updater(world.deps, sleep=world.sleep, monotonic=world.clock).run("0.3.0")
    restore = world.runner_calls("RESTORE")[0]
    assert restore.env["STEWARD_RESTORE_STAMP"] == world.journal()["backup_stamp"] == world.stamp_made_after("stop")
    assert world.project_digest() == world.old_digest and world.journal()["phase"] == "rolled_back"
    assert world.calls.index("run_once:RESTORE:new") < world.calls.index("switch_back") \
        < world.calls.index("up", world.calls.index("switch_back"))
    assert restore.image == "new" and restore.volumes_from == "8" * 64
    assert world.journal()["error"] == "no_answer" and world.journal()["kept"] is not None
    assert world.clock.now - 1000.0 >= UPDATE_WAIT_S
    assert read_install(world.state).release_tag == "v0.2.0"
    assert world.docker.containers[0]["Image"].endswith(world.old_digest)


def test_rollback_falls_back_to_the_old_images_restore(world):
    world.offer()
    world.new_steward_healthy = False
    world.restore_fails = {"new"}
    updater(world).run("0.3.0")
    assert [r.image for r in world.runner_calls("RESTORE")] == ["new", "old"]
    assert world.journal()["phase"] == "rolled_back" and world.project_digest() == world.old_digest


def test_a_restore_that_fails_with_both_images_is_stuck_and_resume_tries_again(world):
    world.offer()
    world.new_steward_healthy = False
    world.restore_fails = {"new", "old"}
    updater(world).run("0.3.0")
    j = world.journal()
    assert j["phase"] == "stuck" and j["error"] == "restore" and unfinished(world.state)
    assert world.project_digest() == world.new_digest       # the new project stays until the books are put back
    world.restore_fails = set()
    updater(world).resume()
    assert world.journal()["phase"] == "rolled_back" and world.project_digest() == world.old_digest
    assert world.runner_calls("RESTORE_RESUME"), "resume first finishes a restore that may have been cut off"


def test_an_old_steward_that_doesnt_come_back_is_stuck(world):
    world.offer()
    world.new_steward_healthy = False
    world.old_comes_back = False
    updater(world).run("0.3.0")
    assert world.journal()["phase"] == "stuck" and world.project_digest() == world.old_digest


def test_a_new_project_compose_cant_start_is_rolled_back(world):
    world.offer()
    original = world.compose._call
    fails = ["up"]

    def up_fails_once(verb):
        if verb in fails:
            fails.remove(verb)
            world.note(verb)
            raise ComposeError("Error response from daemon: something")
        original(verb)
    world.compose._call = up_fails_once
    updater(world).run("0.3.0")
    assert world.journal()["phase"] == "rolled_back" and world.journal()["error"] == "compose"
    assert world.project_digest() == world.old_digest


def test_the_rehearsal_switch_rolls_back_a_healthy_update(world):
    world.deps.rehearse_rollback = True
    world.offer()
    updater(world).run("0.3.0")
    assert world.journal()["phase"] == "rolled_back" and world.project_digest() == world.old_digest
    assert world.clock.slept == [], "it rolls back once the new Steward answers, without waiting"
    assert world.restored


def test_the_gateway_is_replaced_and_put_back_with_steward(world):
    world.run_gateway()
    world.offer()
    world.new_steward_healthy = False
    updater(world).run("0.3.0")
    assert world.calls[:12] == ["healthy", "resolve:steward-manager", "verify:steward-manager:v0.3.0",
                                "pull:steward-manager", "read_files", "resolve:steward", "verify:steward:v0.3.0",
                                "resolve:steward-gateway", "verify:steward-gateway:v0.3.0", "pull:steward",
                                "pull:steward-gateway", "config"]
    assert world.journal()["services"] == ["steward", "gateway"]
    assert world.journal()["to_digests"]["gateway"] == world.registry.index_digest("steward-gateway", "0.3.0")
    # Both were pinned in the one up, and both are back on the old release after the rollback.
    assert world.journal()["phase"] == "rolled_back"
    gateway = next(c for c in world.docker.containers if c["Id"] == "9" * 64)
    assert gateway["Image"] == "ghcr.io/steward-money/steward-gateway:0.2.0" and gateway["State"] == "running"
    # The gateway sits behind a profile the project's .env doesn't turn on: each stop and up, of the new project and
    # of the one put back, names it, or compose would leave the gateway out.
    assert world.compose.profiles == [("stop", ("gateway",)), ("up", ("gateway",)),
                                      ("stop", ("gateway",)), ("up", ("gateway",))]


def test_a_gateway_stopped_for_the_backup_is_started_again_when_the_update_stops(world):
    world.run_gateway()
    world.offer()
    world.backup_answer = (1, b"", b"Traceback")
    updater(world).run("0.3.0")
    assert world.journal()["phase"] == "abandoned"
    assert world.compose.profiles == [("stop", ("gateway",)), ("up", ("gateway",))]
    gateway = next(c for c in world.docker.containers if c["Id"] == "9" * 64)
    assert gateway["Image"] == "ghcr.io/steward-money/steward-gateway:0.2.0" and gateway["State"] == "running"


def test_an_install_with_nothing_to_back_up_keeps_its_copy_in_its_data_folder_and_rolls_back_to_it(world_factory):
    """`steward backup` of an install with no account makes no run and says so in one line (class C of 3c's review),
    so nothing lands in the backup folder. `steward keep`, in a runner of the same image on the same mounts, copies
    the books into a kept set in the data folder instead: a rollback puts that back, and a finished update removes it.
    tests/test_manager_update_empty_install.py runs the same with Steward's own commands on an empty install."""
    from steward.services.backup import NOTHING
    from steward_manager.engine import PATH_ENV
    assert update.NOTHING_TO_BACK_UP == NOTHING
    world = world_factory()
    world.offer()
    world.backup_answer = (0, (NOTHING + "\n").encode())
    updater(world).run("0.3.0")
    j = world.journal()
    (backup,), (keep,) = world.runner_calls("BACKUP"), world.runner_calls("KEEP")
    assert (keep.image, keep.volumes_from, keep.env) == (backup.image, backup.volumes_from, backup.env) == \
        ("old", "5" * 64, {"STEWARD_DATA_DIR": "/data", "STEWARD_KEY_FILE": "/data/steward.key",
                           "STEWARD_BACKUP_DIR": "/data/backups"})
    assert (j["phase"], j["backup_stamp"], j["before"]) == ("done", None, world.kept_sets[0]["id"])
    (removed,) = [e for e in world.docker.execs if e["cmd"] is update.ExecCmd.REMOVE_KEPT]
    assert (removed["container"], removed["env"]) == ("8" * 64, [f"STEWARD_KEPT_ID={j['before']}"])
    assert world.calls.index("run_once:KEEP:old") < world.calls.index("switch")

    again = world_factory()
    again.offer()
    again.backup_answer = (0, (NOTHING + "\n").encode())
    again.new_steward_healthy = False
    updater(again).run("0.3.0")
    j = again.journal()
    assert (j["phase"], j["error"], j["backup_stamp"]) == ("rolled_back", "no_answer", None)
    (restore,) = again.runner_calls("RESTORE")
    assert (restore.image, restore.env) == ("new", {k: v for k, v in keep.env.items() if k in PATH_ENV}
                                            | {"STEWARD_RESTORE_KEPT": j["before"]})
    assert j["kept"] == again.kept_sets[0]["id"] and again.kept_sets[0]["restored"] == f"kept:{j['before']}"
    assert not [e for e in again.docker.execs if e["cmd"] is update.ExecCmd.REMOVE_KEPT]
    assert again.project_digest() == again.old_digest


@pytest.mark.parametrize("answer", [(1, '{"refused": "disk", "message": "No room."}\n'), (0, '{"kept": "../x"}\n'),
                                    (0, "")])
def test_an_install_with_nothing_to_back_up_and_no_copy_isnt_updated(world, answer):
    """Without its copy a rollback couldn't put the books back, so the update stops before anything moves."""
    from steward.services.backup import NOTHING
    world.offer()
    world.backup_answer = (0, (NOTHING + "\n").encode())
    world.keep_answer = answer
    updater(world).run("0.3.0")
    assert (world.journal()["phase"], world.journal()["error"], world.journal()["before"]) == ("abandoned", "backup",
                                                                                               None)
    assert "switch" not in world.calls and world.project_digest() == world.old_digest
    assert world.docker.containers[0]["State"] == "running"


def test_the_old_images_are_removed_only_once_the_journal_says_done(world):
    """A cut between the removal of the previous version's images and the journal's "done" would leave an update that
    resumes as "starting", whose rollback then has to download the old version again."""
    world.offer()
    seen, real = [], world.deps.engine.remove_image

    def remove_image(ref):
        seen.append((ref, world.journal()["phase"]))
        return real(ref)

    world.deps.engine.remove_image = remove_image
    updater(world).run("0.3.0")
    assert seen and all(phase == "done" for _, phase in seen), seen


def test_a_backup_that_says_anything_else_still_stops_the_update(world):
    from steward.services.backup import NOTHING
    world.offer()
    world.backup_answer = (0, (NOTHING + " Or so.\n").encode())
    updater(world).run("0.3.0")
    assert world.journal()["phase"] == "abandoned" and world.journal()["error"] == "backup"


@pytest.mark.parametrize("services, profiles", [
    (["steward"], []),
    (["steward", "gateway"], ["gateway"]),
    (["steward", "proxy"], ["domain"]),
    (["steward", "proxy-lan"], ["lan"]),
    (["steward", "gateway", "proxy", "proxy-lan"], ["domain", "gateway", "lan"]),
])
def test_each_running_release_service_brings_its_profile(services, profiles):
    j = update.Journal(from_tag="v0.2.0", to_tag="v0.3.0", from_digests={}, to_digests={}, manager_digest="",
                       services=services, backup_stamp=None, kept=None, before=None, phase="starting",
                       error=None)
    assert update._profiles(j) == profiles


def test_the_profiles_are_the_release_compose_files_own():
    """PROFILES names, for each release service but Steward, the one profile deploy/compose.yml puts it behind; Steward
    has none, so it always starts."""
    import yaml
    services = yaml.safe_load((Path(__file__).parent.parent / "deploy" / "compose.yml").read_text())["services"]
    assert "profiles" not in services["steward"]
    assert {s: services[s]["profiles"] for s in RELEASE_SERVICES if s != "steward"} == \
        {s: [p] for s, p in update.PROFILES.items()}


def test_the_gateway_is_updated_with_steward(world):
    world.run_gateway()
    world.offer()
    updater(world).run("0.3.0")
    assert world.calls.count("up") == 1 and world.journal()["phase"] == "done"
    assert read_install(world.state).others == {"gateway": world.registry.index_digest("steward-gateway", "0.3.0")}
    gateway = next(c for c in world.docker.containers if c["Id"] == "9" * 64)
    assert gateway["Image"].endswith(world.registry.index_digest("steward-gateway", "0.3.0"))
    assert world.compose.profiles == [("stop", ("gateway",)), ("up", ("gateway",))]


# Phone access

NEW_TS = "sha256:" + "e" * 64          # the Tailscale pin in the new release's compose.yml
ADDRESS = "https://steward.tail1234.ts.net"


def test_an_update_with_phone_access_on_pulls_the_new_tailscale_pin_first(world):
    world.phone_on()
    world.offer("0.3.0", tailscale_digest=NEW_TS)
    Updater(world.deps).run("0.3.0")
    pull = world.effects.index("pull:tailscale/tailscale@" + NEW_TS)
    assert world.effects.index("pull:steward") < pull < world.effects.index("write_project")
    assert world.calls.index("pull:tailscale/tailscale@" + NEW_TS) < world.calls.index("switch")
    assert world.journal()["phase"] == "done"
    assert f"STEWARD_BASE_URL={ADDRESS}" in world.env_text() and world.compose_profiles() == "tailscale"
    # The new project keeps the sidecar as the manager's, and the sidecar runs the new release's pin.
    override = read_override(world.state / "steward" / "compose.manager.yml")["services"]
    assert override["tailscale"] == {"labels": {LABEL: "1"}, "volumes": ["tailscale-state:/var/lib/tailscale"],
                                     "configs": [{"source": "steward-serve", "target": "/config/serve.json"}]}
    assert world.sidecar()["Image"] == "tailscale/tailscale@" + NEW_TS and world.sidecar()["State"] == "running"
    install = read_install(world.state)
    assert install.release_tag == "v0.3.0" and install.phone.address == ADDRESS
    assert install.phone.turned_on_at == "2026-11-25T09:10:00Z"


def test_an_update_never_turns_phone_access_on_or_off(world):
    world.offer("0.3.0", tailscale_digest=NEW_TS)
    updater(world).run("0.3.0")
    assert world.journal()["phase"] == "done"
    assert not any(c.startswith("pull:tailscale") for c in world.calls)
    assert world.compose_profiles() == "" and "STEWARD_BASE_URL" not in world.env_text()
    override = json.loads((world.state / "steward" / "compose.manager.yml").read_text())["services"]
    assert "tailscale" not in override and world.sidecar() is None
    assert read_install(world.state).phone is None


def test_a_rollback_keeps_phone_access_as_it_was(world):
    from tests.manager_fakes import TAILSCALE_IMAGE
    world.phone_on()
    before = (world.state / "steward" / "compose.manager.yml").read_bytes(), world.env_text()
    world.offer("0.3.0", tailscale_digest=NEW_TS)
    world.new_steward_healthy = False
    updater(world).run("0.3.0")
    assert world.journal()["phase"] == "rolled_back" and world.project_digest() == world.old_digest
    assert ((world.state / "steward" / "compose.manager.yml").read_bytes(), world.env_text()) == before
    assert world.compose_profiles() == "tailscale"
    # The old project's pin: still in Docker, since an update removes no image the install ran.
    assert world.sidecar()["Image"] == TAILSCALE_IMAGE and world.sidecar()["State"] == "running"
    assert "remove_image:tailscale" not in " ".join(world.calls)
    assert read_install(world.state).phone.address == ADDRESS


def test_a_new_tailscale_pin_that_cant_be_pulled_changes_nothing(world, monkeypatch):
    from steward_manager.engine import EngineError
    world.phone_on()
    world.offer("0.3.0", tailscale_digest=NEW_TS)
    real = world.deps.engine.pull

    def pull(repo, digest, progress):
        if repo == "tailscale/tailscale":
            raise EngineError(500, "unexpected EOF")
        return real(repo, digest, progress)
    monkeypatch.setattr(world.deps.engine, "pull", pull)
    updater(world).run("0.3.0")
    nothing_changed(world)
    assert world.journal()["error"] == "download" and "write_project" not in world.effects
    assert read_install(world.state).phone.address == ADDRESS and f"STEWARD_BASE_URL={ADDRESS}" in world.env_text()



# An install from before the sidecar's serve config was inline: phone access on, and an override that only labels the
# sidecar, so compose.yml's bind of the project's serve.json stands and `up` would start nothing of it.

NEW_SIDECAR = {"labels": {LABEL: "1"}, "volumes": ["tailscale-state:/var/lib/tailscale"],
               "configs": [{"source": "steward-serve", "target": "/config/serve.json"}]}


def _old_phone_install(world: UpdateWorld) -> Path:
    world.phone_on()
    write_old_override(world)
    with pytest.raises(ComposeError):                  # the state the fix is for: `up` refuses this project
        world.compose.check()
    world.compose.checks.clear()
    return world.state / "steward" / "compose.manager.yml"


def test_a_start_of_an_install_from_before_the_inline_serve_config_starts_steward_and_the_sidecar(world):
    from steward_manager.start import Starter
    override = _old_phone_install(world)
    world.compose.stop()
    others = {n: (world.state / "steward" / n).read_bytes() for n in ("compose.yml", ".env", "tailscale/serve.json")}
    record = (world.state / "install.json").read_bytes()
    world.offline = True
    world.calls.clear()
    s = Starter(world.deps, sleep=world.sleep, monotonic=world.clock)
    s.run()
    assert s.progress().error is None and s.progress().finished
    assert "up" in world.calls and world.sidecar()["State"] == "running"
    assert read_override(override)["services"]["tailscale"] == NEW_SIDECAR
    # Only the override was written: the release's own files and the record are as they were.
    assert {n: (world.state / "steward" / n).read_bytes() for n in others} == others
    assert (world.state / "install.json").read_bytes() == record
    assert world.deps.runs.holder() is None


def test_a_rollback_to_a_project_from_before_the_inline_serve_config_starts_the_old_steward(world):
    override = _old_phone_install(world)
    world.offer("0.3.0", tailscale_digest=NEW_TS)
    world.new_steward_healthy = False
    updater(world).run("0.3.0")
    assert world.journal()["phase"] == "rolled_back" and world.project_digest() == world.old_digest
    assert read_override(override)["services"]["tailscale"] == NEW_SIDECAR
    assert world.sidecar()["State"] == "running" and read_install(world.state).phone.address == ADDRESS


def test_an_update_stopped_at_its_backup_restarts_a_project_from_before_the_inline_serve_config(world):
    override = _old_phone_install(world)
    world.offer("0.3.0", tailscale_digest=NEW_TS)
    world.backup_answer = (1, b"", b"Traceback")
    updater(world).run("0.3.0")
    assert world.journal()["phase"] == "abandoned" and world.calls.count("up") == 1
    assert read_override(override)["services"]["tailscale"] == NEW_SIDECAR
    steward = next(c for c in world.docker.containers if c["Id"] == STEWARD_ID)
    assert steward["State"] == "running" and world.sidecar()["State"] == "running"


def test_an_old_override_that_cant_be_written_again_starts_nothing_and_says_so(world):
    """The serve config is the project's own file. Without it the override stays as it was, and `up` refuses."""
    from steward_manager.start import Starter
    override = _old_phone_install(world)
    world.compose.stop()
    before = override.read_bytes()
    (world.state / "steward" / "tailscale" / "serve.json").unlink()
    world.calls.clear()
    s = Starter(world.deps, sleep=world.sleep, monotonic=world.clock)
    s.run()
    assert s.progress().error == "compose" and "up" not in world.calls and override.read_bytes() == before


def test_with_phone_access_off_no_start_or_rollback_writes_the_override(world):
    from steward_manager.start import Starter
    override = world.state / "steward" / "compose.manager.yml"
    override.write_bytes(override.read_bytes() + b"\n")          # a byte no writer would leave
    before = override.read_bytes()
    world.compose.stop()
    Starter(world.deps, sleep=world.sleep, monotonic=world.clock).run()
    world.offer("0.3.0")
    world.new_steward_healthy = False
    updater(world).run("0.3.0")
    assert world.journal()["phase"] == "rolled_back" and override.read_bytes() == before


def test_the_override_is_written_again_only_under_the_runs_claim(world):
    from steward_manager.runs import NotClaimed, refresh_override
    override = _old_phone_install(world)
    before = override.read_bytes()
    claim = world.deps.runs.take("start")
    claim.end()
    with pytest.raises(NotClaimed):
        refresh_override(world.deps, claim)
    assert override.read_bytes() == before


def test_a_release_whose_tailscale_isnt_pinned_changes_nothing_with_phone_access_on(world):
    from tests.manager_fakes import TAILSCALE_DIGEST, tar_of
    world.phone_on()
    world.offer("0.3.0")
    deploy = Path(__file__).resolve().parents[1] / "deploy"
    unpinned = (deploy / "compose.yml").read_bytes().replace(b"@" + TAILSCALE_DIGEST.encode(), b"")
    world.docker.archive = tar_of("project", [("compose.yml", unpinned),
                                              ("tailscale/serve.json", (deploy / "tailscale/serve.json").read_bytes())])
    updater(world).run("0.3.0")
    nothing_changed(world)
    assert world.journal()["error"] == "download" and "write_project" not in world.effects
    assert not any(c.startswith("pull:tailscale") for c in world.calls)


# Nothing changes

@pytest.mark.parametrize("refused", ["steward-manager", "steward"])
def test_nothing_changes_when_any_signature_fails(world, refused):
    world.offer()
    real = world._verify

    def verify(image, digest, tag):
        real(image, digest, tag)
        if image.endswith("/" + refused):
            from steward_manager.verify import NotSigned
            raise NotSigned("no")
    world.deps.verify = verify
    u = updater(world)
    u.run("0.3.0")
    nothing_changed(world)
    assert world.journal()["error"] == "not_signed" and u.progress()["error"] == "not_signed"
    assert f"pull:{refused}" not in world.calls
    assert not {i for i in world.docker.images if "steward-manager" in i or world.new_digest in i}
    if refused == "steward":
        assert "remove_image:steward-manager" in world.calls


def test_offline_changes_nothing(world):
    world.offer()
    world.offline = True
    updater(world).run("0.3.0")
    nothing_changed(world)
    assert world.journal()["error"] == "offline"


def test_a_download_that_stops_changes_nothing(world):
    world.offer()
    world.docker.fail_on("POST", "/images/create", 500, "unexpected EOF")
    updater(world).run("0.3.0")
    nothing_changed(world)
    assert world.journal()["error"] == "download"


def test_a_release_without_its_project_files_changes_nothing(world):
    world.offer()
    from tests.manager_fakes import tar_of
    world.docker.archive = tar_of("project", [("compose.yml", b"services: {}\n")])
    updater(world).run("0.3.0")
    nothing_changed(world)
    assert world.journal()["error"] == "download"


@pytest.mark.parametrize("skipped", [True, False])
def test_a_skipped_book_stops_the_update_and_starts_the_old_steward(world, skipped):
    world.offer()
    world.backup_answer = ((1, b"/data/backups/steward-directory-20261125-093100.db\n"
                               b"Skipped household: the book couldn't be opened\n") if skipped
                           else (1, b"", b"Traceback"))
    updater(world).run("0.3.0")
    kept = [c for c in world.calls if not c.startswith("remove_image:")]
    assert kept[-3:] == ["stop", "run_once:BACKUP:old", "up"] and "switch" not in world.calls
    assert world.calls[-2:] == ["remove_image:steward-manager", "remove_image:steward"]    # what it downloaded
    j = world.journal()
    assert j["phase"] == "abandoned" and j["error"] == ("skipped" if skipped else "backup")
    assert world.project_digest() == world.old_digest and not (world.state / "steward.next").exists()
    assert not world.restored


def test_an_unhealthy_steward_is_not_updated(world):
    world.offer()
    world.old_steward_healthy = False
    updater(world).run("0.3.0")
    assert world.calls == ["healthy"]
    assert world.journal()["phase"] == "abandoned" and world.journal()["error"] == "unhealthy_before"


def test_a_stopped_steward_is_not_updated(world):
    world.offer()
    world.compose.stop()
    world.calls.clear()
    updater(world).run("0.3.0")
    assert world.calls == [] and world.journal()["error"] == "unhealthy_before"


def test_an_adopted_install_is_not_updated_here(world, monkeypatch):
    from steward_manager import targets
    world.offer()
    c = Container(id="a" * 64, image="ghcr.io/steward-money/steward:0.1.2", labels={}, state="running", mounts=(),
                  name="steward-steward-1", image_id="sha256:" + "6" * 64)
    monkeypatch.setattr(targets, "current", lambda deps: targets.Target(kind="adopted", container=c, paths=None,
                                                                        caps=frozenset()))
    updater(world).run("0.3.0")
    assert world.calls == [] and world.journal()["error"] == "not_current"


def test_no_install_is_not_updated(world):
    world.offer()
    (world.state / "install.json").unlink()
    updater(world).run("0.3.0")
    assert world.calls == [] and world.journal()["error"] == "not_current"


def _publishes_on_all(config):
    config["services"]["steward"]["ports"][0]["host_ip"] = "0.0.0.0"


def _mounts_docker_sock(config):
    config["services"]["tailscale"]["volumes"].append(
        {"type": "bind", "source": "/var/run/docker.sock", "target": "/var/run/docker.sock"})


def _moves_the_data(config):
    config["volumes"]["steward-data"]["name"] = "someone-elses-data"


@pytest.mark.parametrize("breaks", [_publishes_on_all, _mounts_docker_sock, _moves_the_data])
def test_a_release_whose_project_breaks_the_rules_is_refused(world, breaks):
    world.offer()
    world.config_edit = breaks
    updater(world).run("0.3.0")
    nothing_changed(world)
    assert world.journal()["error"] == "unsafe_project" and "config" in world.calls


@pytest.mark.parametrize("source", ["{next}/tailscale/serve.json", "{next}", "/state/steward/keys", "./keys"])
def test_an_update_refuses_a_next_project_that_asks_for_a_manager_only_path(world, source):
    """A release whose compose.yml binds, into a service that will run, a path Docker can't see: found on the next
    project before anything stops, where the old Steward is still answering."""
    world.offer()

    def binds_a_project_path(config):
        config["services"]["steward"]["volumes"].append(
            {"type": "bind", "source": source.replace("{next}", str(world.state / "steward.next")), "target": "/keys"})
    world.config_edit = binds_a_project_path
    before = read_install(world.state)
    updater(world).run("0.3.0")
    nothing_changed(world)
    assert world.journal()["error"] == "unsafe_project" and read_install(world.state) == before


@pytest.mark.parametrize("device", ["{next}/keys", "/state/steward/keys", "//state/steward/keys", "./keys"])
def test_an_update_refuses_a_next_project_whose_volume_binds_a_manager_only_folder(world, device):
    """The same path asked for through a named volume's driver options (type none, o bind): found on the next
    project, and the update is abandoned before anything stops."""
    world.offer()

    def binds_through_a_volume(config):
        config["volumes"]["keys"] = {"name": "steward_keys", "driver": "local", "driver_opts": {
            "type": "none", "o": "bind", "device": device.replace("{next}", str(world.state / "steward.next"))}}
        config["services"]["steward"]["volumes"].append({"type": "volume", "source": "keys", "target": "/keys"})
    world.config_edit = binds_through_a_volume
    before = read_install(world.state)
    updater(world).run("0.3.0")
    nothing_changed(world)
    assert world.journal()["phase"] == "abandoned" and world.journal()["error"] == "unsafe_project"
    assert read_install(world.state) == before and "stop" not in world.calls


def test_an_update_checks_the_next_project_with_the_profiles_it_will_start(world):
    world.offer()
    made = []
    compose_at = world.deps.compose_at

    def kept(folder):
        made.append(compose_at(folder))
        return made[-1]
    world.deps = replace(world.deps, compose_at=kept)
    world.run_gateway()
    updater(world).run("0.3.0")
    assert world.journal()["phase"] == "done"
    assert [c.checks for c in made if c.checks] == [[("gateway",)]]


def test_the_sidecars_own_bind_is_gone_from_the_next_project_while_phone_access_is_on(world):
    """With phone access off, compose.yml's sidecar still binds the project's serve.json and never runs, so it stops
    no update (every update above). With it on, the next project has no such bind, and the update goes through."""
    off = project_config(world.state / "steward")["services"]["tailscale"]["volumes"]
    assert [v["source"] for v in off if v["type"] == "bind"] == [str(world.state / "steward/tailscale/serve.json")]
    world.phone_on()
    world.offer()
    updater(world).run("0.3.0")
    assert world.journal()["phase"] == "done" and read_install(world.state).release_tag == "v0.3.0"
    on = project_config(world.state / "steward")
    assert [v["type"] for v in on["services"]["tailscale"]["volumes"]] == ["volume"]
    assert on["services"]["tailscale"]["configs"] == [{"source": "steward-serve", "target": "/config/serve.json"}]
    assert "file" not in on["configs"]["steward-serve"]


# The rules a new project must keep

def _shipped(tmp_path, backups: str | None = None) -> dict:
    from steward_manager.project import write_project
    from pathlib import Path
    deploy = Path(__file__).resolve().parents[1] / "deploy"
    folder = write_project(tmp_path, deploy, "v0.3.0", "sha256:" + "a" * 64,
                           others={"gateway": "sha256:" + "b" * 64},
                           backups=(backups, backups) if backups else None)
    return project_config(folder)


def test_the_shipped_project_passes(tmp_path):
    check_project(_shipped(tmp_path, "/run/desktop/mnt/host/c/Users/alex/Documents/Steward backups"),
                  "steward_steward-data")


@pytest.mark.parametrize("edit", [
    lambda c: c["services"]["steward"]["ports"].append(
        {"mode": "ingress", "host_ip": "127.0.0.1", "target": 8421, "published": "8421", "protocol": "tcp"}),
    lambda c: c["services"]["steward"]["ports"][0].update(published="18420"),
    lambda c: c["services"]["steward"]["ports"][0].update(target=8421),
    lambda c: c["services"]["steward"]["ports"][0].update(host_ip=""),
    lambda c: c["services"]["steward"]["ports"][0].pop("host_ip"),
    lambda c: c["services"]["steward"]["ports"][0].update(protocol="udp"),
    lambda c: c["services"]["steward"].pop("ports"),
    lambda c: c["services"]["steward"].update(network_mode="host"),
    lambda c: c["services"].pop("steward"),
    lambda c: c["services"]["steward"]["volumes"].pop(0),
    lambda c: c["services"]["steward"]["volumes"].__setitem__(0, {"type": "bind", "source": "/home/alex/data",
                                                                  "target": "/data"}),
    lambda c: c["services"]["steward"]["volumes"].append({"type": "volume", "source": "other", "target": "/data"}),
    lambda c: c["volumes"].pop("steward-data"),
    lambda c: c["services"]["gateway"]["volumes"].append({"type": "bind", "source": "/run/docker.sock",
                                                          "target": "/x"}),
    lambda c: c["services"]["gateway"]["volumes"].append({"type": "bind", "source": "//var/run/docker.sock",
                                                          "target": "/x"}),
    lambda c: c["services"]["gateway"]["volumes"].append({"type": "bind", "source": "/var/run/", "target": "/x"}),
    lambda c: c["services"]["gateway"]["volumes"].append({"type": "bind", "source": "/", "target": "/host"}),
    lambda c: c["services"]["gateway"]["volumes"].append(
        {"type": "bind", "source": "/Users/alex/.docker/run/docker.sock", "target": "/x"}),
    lambda c: c["services"]["gateway"]["volumes"].append({"type": "npipe", "source": "\\\\.\\pipe\\docker_engine",
                                                          "target": "/x"}),
    lambda c: c["volumes"].update(sock={"name": "s", "driver_opts": {"type": "none", "o": "bind",
                                                                     "device": "/var/run"}}),
    lambda c: c.update(services=[]),
])
def test_a_project_that_publishes_steward_elsewhere_moves_its_books_or_mounts_docker_is_refused(tmp_path, edit):
    config = _shipped(tmp_path)
    edit(config)
    with pytest.raises(UnsafeProject):
        check_project(config, "steward_steward-data")


def test_a_bind_install_keeps_its_folder(tmp_path):
    config = _shipped(tmp_path)
    config["services"]["steward"]["volumes"][0] = {"type": "bind", "source": "/home/alex/steward/data",
                                                   "target": "/data"}
    check_project(config, "/home/alex/steward/data")
    with pytest.raises(UnsafeProject):
        check_project(config, "/home/kit/steward/data")


# Cut off at any step

@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(cut=st.integers(min_value=0, max_value=25), healthy_new=st.booleans(), phone=st.booleans())
def test_an_update_cut_off_at_any_step_resumes_to_all_old_or_all_new(world_factory, cut, healthy_new, phone):
    w = world_factory()
    if phone:
        w.phone_on()
    w.offer("0.3.0", tailscale_digest=NEW_TS)
    w.new_steward_healthy = healthy_new
    w.crash_on_side_effect(cut)
    with contextlib.suppress(Crash):
        Updater(w.deps, sleep=w.sleep, monotonic=w.clock).run("0.3.0")
    w.stop_crashing()
    Updater(w.deps, sleep=w.sleep, monotonic=w.clock).resume()
    end = w.journal()["phase"] if (w.state / JOURNAL_FILE).exists() else None     # None: cut before it began
    assert end in {"done", "rolled_back", "abandoned", None}
    if end == "done":
        assert w.project_digest() == w.new_digest and healthy_new
        assert read_install(w.state).steward_digest == w.new_digest
    else:
        assert w.project_digest() == w.old_digest and w.restored_iff_new_started()
        assert read_install(w.state).steward_digest == w.old_digest
    assert not (w.state / "steward.next").exists()
    running = [c for c in w.docker.containers if c["State"] == "running" and c is not w.sidecar()]
    assert [c["Image"].split("@")[1] for c in running] == [w.project_digest()]
    # Phone access is as it was, whichever way it ended.
    assert (read_install(w.state).phone is not None) == phone == (f"STEWARD_BASE_URL={ADDRESS}" in w.env_text())
    if phone:
        pin = "@".join(pinned_tailscale(w.state / "steward" / "compose.yml"))
        assert w.sidecar()["State"] == "running" and w.sidecar()["Image"] == pin
        assert pin.endswith(NEW_TS) == (end == "done")


def test_cut_offs_reach_every_phase(world_factory):
    """The property above cuts within the first 25 side effects: they reach the switch, the start and the done."""
    w = world_factory()
    w.offer()
    updater(w).run("0.3.0")
    assert "switch" in w.effects[:25] and "journal:starting" in w.effects[:25] and "journal:done" in w.effects[:25]


def test_a_cut_off_rollback_finishes_putting_back(world_factory):
    w = world_factory()
    w.offer()
    w.new_steward_healthy = False
    updater(w).run("0.3.0")
    every = list(w.effects)
    for cut in range(every.index("journal:rolling_back"), len(every)):
        w = world_factory()
        w.offer()
        w.new_steward_healthy = False
        w.crash_on_side_effect(cut)
        with contextlib.suppress(Crash):
            updater(w).run("0.3.0")
        w.stop_crashing()
        updater(w).resume()
        assert w.journal()["phase"] == "rolled_back", every[cut]
        assert w.project_digest() == w.old_digest and w.restored
        assert len(w.kept_sets) == 1 and w.journal()["kept"] == w.kept_sets[0]["id"], every[cut]


def test_resume_without_an_unfinished_journal_does_nothing(world):
    updater(world).resume()
    assert world.calls == [] and not (world.state / JOURNAL_FILE).exists()
    world.offer()
    updater(world).run("0.3.0")
    calls = list(world.calls)
    updater(world).resume()
    assert world.calls == calls


# What is kept

def test_no_journal_or_answer_holds_the_environment(world):
    world.offer()
    world.new_steward_healthy = False
    secret = b"STEWARD_SMTP_PASSWORD=hunter2"
    real = world._run_answer

    def chatty(runner_id, cmd, body):
        code, stdout, *rest = real(runner_id, cmd, body)
        return code, stdout, secret + b"\n"
    world.docker.run_hook = chatty
    world.docker.container_logs["8" * 64] = b""
    u = updater(world)
    u.run("0.3.0")
    for path in world.state.rglob("*"):
        if not path.is_file() or path.name in (".env", "compose.yml", "serve.json"):
            continue
        text = path.read_text("utf-8", "replace")
        assert "STEWARD_SMTP" not in text and "hunter2" not in text, path
        assert not re.search(r"^\s*[A-Z_]+=", text, re.MULTILINE), path
    assert "hunter2" not in json.dumps(u.progress())
    assert set(world.journal()) == {"from_tag", "to_tag", "from_digests", "to_digests", "manager_digest", "services",
                                    "backup_stamp", "kept", "before", "phase", "error"}


def test_the_journal_is_written_whole_before_each_phase(world):
    world.offer()
    updater(world).run("0.3.0")
    phases = [e.removeprefix("journal:") for e in world.effects if e.startswith("journal:")]
    assert phases == ["checking", "downloading", "stopping", "backing_up", "switching", "starting", "done"]
    assert oct((world.state / JOURNAL_FILE).stat().st_mode & 0o777) == "0o600"
    assert world.effects.index("journal:stopping") < world.effects.index("stop") \
        < world.effects.index("journal:backing_up") < world.effects.index("run_once:BACKUP:old") \
        < world.effects.index("journal:switching") < world.effects.index("switch") \
        < world.effects.index("journal:starting") < world.effects.index("up")


def test_the_names_are_the_releases(world):
    assert RELEASE_SERVICES == {"steward": "ghcr.io/steward-money/steward",
                                "gateway": "ghcr.io/steward-money/steward-gateway",
                                "proxy": "ghcr.io/steward-money/steward-proxy",
                                "proxy-lan": "ghcr.io/steward-money/steward-proxy"}
    assert SHIPPED_NAMES == {"compose.yml", "tailscale/serve.json"} and UPDATE_WAIT_S == 900


# Starting it

def test_only_the_version_the_notice_offers_starts(world):
    u = updater(world)
    with pytest.raises(NotOffered):
        u.start("0.3.0")
    world.offer()
    with pytest.raises(NotOffered):
        u.start("0.4.0")
    u.start("0.3.0")
    wait_until(lambda: u.progress()["phase"] == "done", "the update to finish")
    assert read_install(world.state).release_tag == "v0.3.0"


def test_an_unfinished_update_refuses_another(world):
    world.offer()
    world.new_steward_healthy = False
    world.old_comes_back = False
    u = updater(world)
    u.run("0.3.0")
    assert world.journal()["phase"] == "stuck"
    calls = list(world.calls)
    for again in (u.start, u.run):
        with pytest.raises(Unfinished) as e:
            again("0.3.0")
        assert e.value.who == "update"
    assert world.calls == calls


def test_an_update_stuck_here_leaves_stop_and_its_own_resume_open_and_refuses_the_rest(world):
    world.offer()
    world.new_steward_healthy = False
    world.old_comes_back = False
    updater(world).run("0.3.0")
    assert world.journal()["phase"] == "stuck"
    assert world.client.get("/api/busy").json() == {"who": None, "unfinished": "update"}
    calls = list(world.calls)
    for path, body in (("/api/update", {"version": "0.3.0"}), ("/api/phone/on", None), ("/api/ask/on", None)):
        r = world.client.post(path, json=body, headers=world.write_headers)
        assert (r.status_code, r.json()) == (409, {"error": "unfinished", "who": "update"}), path
    assert world.calls == calls
    assert world.client.post("/api/stop", headers=world.write_headers).status_code == 202
    assert world.calls[len(calls):] == ["stop"]
    world.old_comes_back = True
    r = world.client.post("/api/update/resume", headers=world.write_headers)
    assert (r.status_code, r.json()) == (202, {})
    wait_until(lambda: not world.client.get("/api/update/progress").json()["running"], "the resume to end")
    # The resume put the old release back and Steward runs: the stuck journal is gone (finished, so nothing waits)
    assert (world.journal()["phase"], world.journal()["error"]) == ("rolled_back", "no_answer")
    assert not unfinished(world.state)
    assert world.client.get("/api/busy").json() == {"who": None, "unfinished": None}
    assert world.calls[len(calls):] == ["stop", "stop", "switch_back", "up", "healthy"]
    assert [c["State"] for c in world.docker.containers if c["Id"] == STEWARD_ID] == ["running"]


def test_the_routes_start_report_and_resume(world):
    world.offer()
    r = world.client.post("/api/update", json={"version": "0.4.0"}, headers=world.write_headers)
    assert r.status_code == 409 and r.json() == {"error": "not_offered"}
    r = world.client.post("/api/update", json={"version": "0.3.0", "extra": 1}, headers=world.write_headers)
    assert r.status_code == 422 and "extra" not in r.text
    r = world.client.post("/api/update", json={"version": "0.3.0"}, headers=world.write_headers)
    assert r.status_code == 202
    # The journal says done before the thread has cleared its folders and let go: wait for both.
    wait_until(lambda: (lambda p: p["phase"] == "done" and p["running"] is False)(
        world.client.get("/api/update/progress").json()), "the update to finish")
    p = world.client.get("/api/update/progress").json()
    assert set(p) == {"phase", "error", "from", "to", "download", "lines", "next_line", "running", "pruned",
                      "window"}
    assert p["to"] == "0.3.0" and p["running"] is False
    r = world.client.post("/api/update/resume", headers=world.write_headers)
    assert r.status_code == 202


def test_the_window_resumes_an_unfinished_update_before_it_listens(world, monkeypatch):
    from steward_manager import server
    world.offer()
    world.new_steward_healthy = False
    world.old_comes_back = False
    updater(world).run("0.3.0")
    assert unfinished(world.state)
    order = []
    monkeypatch.setattr(server, "STATE", world.state)
    monkeypatch.setattr(server.Updater, "resume_in_background", lambda self: order.append("resume"))
    monkeypatch.setattr(server.uvicorn, "Server", FakeUvicorn(then=lambda app: order.append("listen")))
    server.serve()
    assert order == ["resume", "listen"]
    (world.state / JOURNAL_FILE).unlink()
    order.clear()
    server.serve()
    assert order == ["listen"]


def test_resume_in_background_runs_resume_on_a_thread(world):
    world.offer()
    world.new_steward_healthy = False
    world.old_comes_back = False
    u = updater(world)
    u.run("0.3.0")
    world.old_comes_back = True
    u.resume_in_background()
    wait_until(lambda: world.journal()["phase"] == "rolled_back", "the rollback to finish")


def test_a_switch_cut_between_its_two_moves_carries_on(world, monkeypatch):
    import os
    from pathlib import Path
    world.offer()
    real = os.replace

    def replace(a, b):
        if Path(a).name == "steward.next":
            raise Crash("between the moves")
        return real(a, b)
    monkeypatch.setattr(os, "replace", replace)
    with contextlib.suppress(Crash):
        updater(world).run("0.3.0")
    monkeypatch.setattr(os, "replace", real)
    assert (world.state / "steward.previous").exists() and not (world.state / "steward").exists()
    updater(world).resume()
    assert world.journal()["phase"] == "done" and world.project_digest() == world.new_digest


@pytest.mark.parametrize("cut", ["before_the_first_move", "between_the_moves", "after_both_moves"])
def test_a_switch_cut_anywhere_resumes_into_the_new_project(world, monkeypatch, cut):
    """The journal says switching once the backup is made, before either move: resume finishes the switch from
    wherever it stopped and starts the new release, and never reports the backup as failed."""
    import os
    world.offer()
    real_replace, real_switch = os.replace, update._switch

    def replace(a, b):
        if (Path(a).name, Path(b).name) == {"before_the_first_move": ("steward", "steward.previous"),
                                             "between_the_moves": ("steward.next", "steward")}.get(cut):
            raise Crash(cut)
        return real_replace(a, b)

    def switch_then_crash(state):
        real_switch(state)
        raise Crash(cut)
    if cut == "after_both_moves":
        monkeypatch.setattr(update, "_switch", switch_then_crash)
    else:
        monkeypatch.setattr(os, "replace", replace)
    with contextlib.suppress(Crash):
        updater(world).run("0.3.0")
    monkeypatch.setattr(os, "replace", real_replace)
    monkeypatch.setattr(update, "_switch", real_switch)
    assert world.journal()["phase"] == "switching" and world.journal()["backup_stamp"]
    updater(world).resume()
    j = world.journal()
    assert (j["phase"], j["error"]) == ("done", None) and world.project_digest() == world.new_digest
    assert read_install(world.state).release_tag == "v0.3.0"
    assert not (world.state / "steward.next").exists() and not (world.state / "steward.previous").exists()


def test_a_rollback_cut_after_its_restore_finished_adopts_that_kept_set(world_factory):
    """The restore in Steward's runner finished (its journal is gone) but the window closed before update.json took
    the kept set's id: resume finds the set that restore made from this update's backup and doesn't restore again."""
    w = world_factory()
    w.offer()
    w.new_steward_healthy = False
    updater(w).run("0.3.0")
    every = list(w.effects)
    first = every.index("journal:rolling_back")
    after_restore = every.index("journal:rolling_back", first + 1)      # the write that takes j.kept
    w = world_factory()
    w.offer()
    w.new_steward_healthy = False
    w.crash_on_side_effect(after_restore)
    with contextlib.suppress(Crash):
        updater(w).run("0.3.0")
    w.stop_crashing()
    assert w.journal()["kept"] is None and len(w.kept_sets) == 1
    updater(w).resume()
    j = w.journal()
    assert j["phase"] == "rolled_back" and w.project_digest() == w.old_digest
    assert len(w.kept_sets) == 1 and j["kept"] == w.kept_sets[0]["id"]
    assert w.kept_sets[0]["restored"] == f"stamp:{j['backup_stamp']}"


def test_the_fake_restore_runner_puts_back_a_kept_set_as_well_as_a_nights_copy(world):
    """The window's Undo restores a kept set; a fake that only knew the night's copy failed it in the e2e run."""
    from steward_manager.engine import ExecCmd
    body = {"Image": "old", "Env": ["STEWARD_RESTORE_KEPT=20261125-094000"]}
    code, out = world._run_answer("a" * 64, ExecCmd.RESTORE, body)
    answer = json.loads(out)
    assert code == 0 and answer["restored"] == "kept:20261125-094000" and answer["kept"]


# Ask

NEW_OLLAMA = "sha256:" + "d" * 64       # the Ollama pin in the new release's compose.yml


def _override(world: UpdateWorld) -> dict:
    return json.loads((world.state / "steward" / "compose.manager.yml").read_text())["services"]


def test_an_update_with_ask_on_moves_the_gateway_and_keeps_ask(world):
    world.ask_on("app")
    world.offer("0.3.0")
    updater(world).run("0.3.0")
    new_gateway = world.registry.index_digest("steward-gateway", "0.3.0")
    assert world.journal()["phase"] == "done" and "pull:steward-gateway" in world.calls
    assert world.gateway()["Image"].endswith(new_gateway) and world.gateway()["State"] == "running"
    assert _override(world)["gateway"]["image"].endswith(new_gateway)
    install = read_install(world.state)
    assert install.ask.on and install.ask.ollama == "app" and install.ask.turned_on_at == "2026-11-25T09:20:00Z"
    assert install.others == {"gateway": new_gateway} and "STEWARD_GATEWAY_URL=http://gateway:8430" in world.env_text()
    assert _override(world)["gateway"]["environment"] == {"STEWARD_GATEWAY_OLLAMA": "app"}


def test_an_update_with_ollama_in_docker_pulls_the_new_pin_first(world):
    world.ask_on("docker")
    world.offer("0.3.0", ollama_digest=NEW_OLLAMA)
    updater(world).run("0.3.0")
    pull = "pull:ollama/ollama@" + NEW_OLLAMA
    assert world.journal()["phase"] == "done"
    assert world.calls.index("pull:steward-gateway") < world.calls.index(pull) < world.calls.index("stop")
    assert world.effects.index(pull) < world.effects.index("write_project")
    assert world.ollama()["Image"].endswith(NEW_OLLAMA) and world.ollama()["State"] == "running"
    assert read_install(world.state).ask.ollama == "docker"
    assert "ollama-gpu" in _override(world) and "ollama-pull" in _override(world)


def test_an_update_with_ollama_in_the_app_pulls_no_ollama_image(world):
    world.ask_on("app")
    world.offer("0.3.0", ollama_digest=NEW_OLLAMA)
    updater(world).run("0.3.0")
    assert world.journal()["phase"] == "done" and not any(c.startswith("pull:ollama") for c in world.calls)


def test_a_new_ollama_pin_that_cant_be_pulled_changes_nothing(world, monkeypatch):
    from steward_manager.engine import EngineError
    world.ask_on("docker")
    world.offer("0.3.0", ollama_digest=NEW_OLLAMA)
    real = world.deps.engine.pull

    def pull(repo, digest, progress):
        if repo == "ollama/ollama":
            raise EngineError(500, "unexpected EOF")
        return real(repo, digest, progress)
    monkeypatch.setattr(world.deps.engine, "pull", pull)
    updater(world).run("0.3.0")
    nothing_changed(world)
    assert world.journal()["error"] == "download" and read_install(world.state).ask.on


def test_an_update_with_ask_off_drops_the_old_gateway_pin_and_the_next_turn_on_downloads(world):
    world.ask_on("docker", on=False)
    assert "gateway" in read_install(world.state).others
    world.offer("0.3.0", ollama_digest=NEW_OLLAMA)
    updater(world).run("0.3.0")
    assert world.journal()["phase"] == "done"
    assert not any(c.startswith(("pull:steward-gateway", "pull:ollama")) for c in world.calls)
    install = read_install(world.state)
    assert install.ask is not None and not install.ask.on and install.ask.ollama == "docker"
    assert "gateway" not in install.others and "gateway" not in _override(world)
    assert "STEWARD_GATEWAY_URL" not in world.env_text() and world.gateway() is None and world.ollama() is None


def test_a_rollback_with_ask_on_puts_the_old_gateway_and_its_pin_back(world):
    world.ask_on("docker")
    before = ((world.state / "steward" / "compose.manager.yml").read_bytes(), world.env_text(),
              read_install(world.state))
    world.offer("0.3.0", ollama_digest=NEW_OLLAMA)
    world.new_steward_healthy = False
    updater(world).run("0.3.0")
    assert world.journal()["phase"] == "rolled_back"
    assert ((world.state / "steward" / "compose.manager.yml").read_bytes(), world.env_text(),
            read_install(world.state)) == before
    assert world.gateway()["Image"].endswith(world.registry.index_digest("steward-gateway", "0.2.0"))
    assert world.gateway()["State"] == "running" and world.ollama()["State"] == "running"
    assert not world.ollama()["Image"].endswith(NEW_OLLAMA)


@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(cut=st.integers(min_value=0, max_value=30), healthy_new=st.booleans(),
       ask=st.sampled_from([None, "app", "docker", "off"]))
def test_an_update_cut_off_at_any_step_with_ask_on_resumes_to_all_old_or_all_new(world_factory, cut, healthy_new, ask):
    w = world_factory()
    if ask is not None:
        w.ask_on("docker" if ask == "off" else ask, on=ask != "off")
    w.offer("0.3.0", ollama_digest=NEW_OLLAMA)
    w.new_steward_healthy = healthy_new
    w.crash_on_side_effect(cut)
    with contextlib.suppress(Crash):
        Updater(w.deps, sleep=w.sleep, monotonic=w.clock).run("0.3.0")
    w.stop_crashing()
    Updater(w.deps, sleep=w.sleep, monotonic=w.clock).resume()
    end = w.journal()["phase"] if (w.state / JOURNAL_FILE).exists() else None     # None: cut before it began
    assert end in {"done", "rolled_back", "abandoned", None}
    install = read_install(w.state)
    if end == "done":
        assert w.project_digest() == w.new_digest and install.steward_digest == w.new_digest
    else:
        assert w.project_digest() == w.old_digest and install.steward_digest == w.old_digest
    assert not (w.state / "steward.next").exists()
    on = ask in ("app", "docker")
    assert (install.ask is not None) == (ask is not None) and (install.ask is not None and install.ask.on) == on
    assert ("STEWARD_GATEWAY_URL=http://gateway:8430" in w.env_text()) == on
    if on:
        gateway = w.registry.index_digest("steward-gateway", "0.3.0" if end == "done" else "0.2.0")
        assert _override(w)["gateway"]["image"].endswith(gateway) and install.others == {"gateway": gateway}
        assert w.gateway()["Image"].endswith(gateway) and w.gateway()["State"] == "running"
    else:
        assert "gateway" not in _override(w) and w.gateway() is None
    if ask == "docker":
        pin = "@".join(pinned_ollama(w.state / "steward" / "compose.yml"))
        assert w.ollama()["Image"] == pin and w.ollama()["State"] == "running"
        assert pin.endswith(NEW_OLLAMA) == (end == "done")


def _published(folder: Path, active: tuple[str, ...]) -> dict[str, list]:
    """What each service the project starts under `active` publishes, read from the files the manager wrote there:
    compose.yml's ports (its merge keys followed) and the override's, which compose adds to them. A service with
    profiles starts only when one of them is active."""
    import yaml
    shipped = yaml.safe_load((folder / "compose.yml").read_text())["services"]
    override = json.loads((folder / "compose.manager.yml").read_text())["services"]
    out = {}
    for name in sorted(shipped.keys() | override.keys()):
        base, over = shipped.get(name) or {}, override.get(name) or {}
        named = set(base.get("profiles", [])) | set(over.get("profiles", []))
        if named and not named & set(active):
            continue
        ports = [*base.get("ports", []), *over.get("ports", [])]
        if ports:
            out[name] = ports
    return out


def test_the_next_project_with_ask_on_still_publishes_only_steward(world):
    world.ask_on("docker")
    world.offer("0.3.0", ollama_digest=NEW_OLLAMA)
    updater(world).run("0.3.0")
    assert world.journal()["phase"] == "done"
    folder = world.state / "steward"
    check_project(project_config(folder), "steward_steward-data")
    active = profiles(read_install(world.state))
    assert active == ("gateway", "ollama-nvidia")
    # Every service it starts, the model's one-shot download included: only Steward is published, on this machine.
    assert _published(folder, (*active, "ollama-pull")) == {"steward": ["127.0.0.1:8420:8420"]}
    assert _published(folder, ("domain",))["proxy"]          # the reading sees a published port where there is one


# Old images go after a finished update

STEWARD_REPO = "ghcr.io/steward-money/steward"
GATEWAY_REPO = "ghcr.io/steward-money/steward-gateway"


def had_pulled(world, *refs: str) -> None:
    """Docker has these images: the ones the old install ran."""
    world.docker.images.update(refs)


def old_steward(world) -> str:
    ref = f"{STEWARD_REPO}@{world.old_digest}"
    had_pulled(world, ref)
    return ref


def test_a_finished_update_removes_the_previous_versions_images_and_nothing_else(world):
    old = old_steward(world)
    world.offer("0.3.0")
    u = updater(world)
    u.run("0.3.0")
    assert world.journal()["phase"] == "done"
    assert world.removed_images == [old]
    assert u.progress()["pruned"] == 1


def test_with_ask_and_phone_on_the_old_gateway_and_the_changed_pins_go_too(world):
    from tests.manager_fakes import OLLAMA_IMAGE, TAILSCALE_IMAGE
    world.phone_on()
    world.ask_on("docker")
    old_gateway = f"{GATEWAY_REPO}@{world.registry.index_digest('steward-gateway', '0.2.0')}"
    had_pulled(world, old_gateway, TAILSCALE_IMAGE, OLLAMA_IMAGE)
    old = old_steward(world)
    world.offer("0.3.0", tailscale_digest=NEW_TS, ollama_digest=NEW_OLLAMA)
    u = updater(world)
    u.run("0.3.0")
    assert world.journal()["phase"] == "done"
    assert sorted(world.removed_images) == sorted([old, old_gateway, TAILSCALE_IMAGE, OLLAMA_IMAGE])
    assert u.progress()["pruned"] == 4


def test_a_pin_that_did_not_change_is_kept(world):
    from tests.manager_fakes import OLLAMA_IMAGE, TAILSCALE_IMAGE
    world.phone_on()
    world.ask_on("docker")
    had_pulled(world, TAILSCALE_IMAGE, OLLAMA_IMAGE)
    world.offer("0.3.0")
    updater(world).run("0.3.0")
    assert TAILSCALE_IMAGE not in world.removed_images and OLLAMA_IMAGE not in world.removed_images


def test_an_image_another_container_still_uses_is_kept_quietly(world, monkeypatch):
    from steward_manager.engine import Engine
    old_steward(world)

    def in_use(self, ref):
        raise EngineError(409, "conflict: image is being used by a running container")
    monkeypatch.setattr(Engine, "remove_image", in_use)
    world.offer("0.3.0")
    u = updater(world)
    u.run("0.3.0")
    assert world.journal()["phase"] == "done" and u.progress()["pruned"] == 0


@pytest.mark.parametrize("how", ["rollback", "abandoned"])
def test_a_rollback_and_an_abandoned_update_remove_no_image_the_install_ran(world, how):
    old = old_steward(world)
    world.offer("0.3.0")
    if how == "rollback":
        world.new_steward_healthy = False
    else:
        world.offline = True
    u = updater(world)
    u.run("0.3.0")
    assert world.journal()["phase"] in {"rolled_back", "abandoned"}
    assert old not in world.removed_images and u.progress()["pruned"] == 0


def test_an_update_resumed_to_done_prunes_too(world_factory):
    for cut in range(25):
        w = world_factory()
        old = old_steward(w)
        w.offer("0.3.0")
        w.crash_on_side_effect(cut)
        with contextlib.suppress(Crash):
            updater(w).run("0.3.0")
        w.stop_crashing()
        if (w.state / JOURNAL_FILE).exists() and w.journal()["phase"] == "starting":
            u = updater(w)
            u.resume()
            assert w.journal()["phase"] == "done" and old in w.removed_images
            assert u.progress()["pruned"] == 1
            return
    pytest.fail("no cut-off left the update in starting")


def test_the_journal_keeps_its_shape(world):
    old_steward(world)
    world.offer("0.3.0")
    updater(world).run("0.3.0")
    assert set(world.journal()) == {"from_tag", "to_tag", "from_digests", "to_digests", "manager_digest", "services",
                                    "backup_stamp", "kept", "before", "phase", "error"}


def test_a_cut_off_update_journaled_before_3c_is_resumed(world_factory):
    """A journal written by 3b's window has no `before` (3c's account-less kept set): it reads as None and resumes."""
    w = world_factory()
    w.offer()
    updater(w).run("0.3.0")
    cut = w.effects.index("journal:starting") + 1
    w = world_factory()
    w.offer()
    w.crash_on_side_effect(cut)
    with contextlib.suppress(Crash):
        updater(w).run("0.3.0")
    w.stop_crashing()
    old = w.journal()
    assert old["phase"] == "starting" and old.pop("before") is None
    (w.state / JOURNAL_FILE).write_text(json.dumps(old) + "\n")
    assert unfinished(w.state)
    updater(w).resume()
    assert w.journal()["phase"] == "done" and w.journal()["before"] is None
    assert w.project_digest() == w.new_digest


# Project 8: once the update is done the window hands over to its successor

WINDOW_ID = "1" * 64
MANAGER = "ghcr.io/steward-money/steward-manager"
DOCUMENTS = "C:\\Users\\alex\\Documents"


class Leaves:
    """deps.idle, recorded."""

    def __init__(self) -> None:
        self.left: list[float] = []

    def leave_in(self, seconds: float) -> None:
        self.left.append(seconds)

    def touch(self) -> None:
        """A request with the token: nothing to record here."""


def in_a_window(world: UpdateWorld, monkeypatch, name: str = "steward-manager") -> Leaves:
    """The update runs in a kept setup window, as Docker lists it and as the window finds itself (its HOSTNAME)."""
    from steward_manager.engine import WINDOW_LABEL
    world.docker.add_container(WINDOW_ID, f"{MANAGER}@sha256:" + "0" * 64, names=(name,), labels={WINDOW_LABEL: "1"})
    world.docker.named_ids = ["3" * 64]
    monkeypatch.setenv("HOSTNAME", WINDOW_ID[:12])
    world.deps.host_documents = DOCUMENTS
    world.deps.idle = Leaves()
    return world.deps.idle


def windows(world: UpdateWorld) -> dict[str, dict]:
    return {c["Names"][0].removeprefix("/"): c for c in world.docker.containers if c["Image"].startswith(MANAGER)}


def named_creates(world: UpdateWorld) -> list:
    return [r for r in world.docker.requests if r.method == "POST" and r.url.path.endswith("/containers/create")
            and "name" in r.url.params]


def test_a_finished_update_hands_the_window_over_and_offers_no_line(world, monkeypatch):
    from steward_manager.engine import window_spec
    idle = in_a_window(world, monkeypatch)
    world.offer()
    u = updater(world)
    assert u.progress()["window"] is None
    u.run("0.3.0")
    p = u.progress()
    assert (p["phase"], p["window"], p["next_line"], p["running"]) == ("done", "replaced", None, False)
    assert idle.left == [120]
    made = windows(world)
    assert set(made) == {"steward-manager", "steward-manager-previous"}
    assert made["steward-manager-previous"]["Id"] == WINDOW_ID
    new = made["steward-manager"]
    assert new["Image"] == f"{MANAGER}@{world.manager_digest('0.3.0')}" and new["State"] == "created"
    (create,) = named_creates(world)
    assert json.loads(create.content) == window_spec(world.manager_digest("0.3.0"), DOCUMENTS, "v0.3.0")
    # The record and the journal were written first, and the image was checked a second time, here.
    assert world.calls == [*HAPPY, "verify:steward-manager:v0.3.0"]
    assert "journal:done" in world.effects and world.effects[-1] == "verify:steward-manager:v0.3.0"
    assert read_install(world.state).release_tag == "v0.3.0"
    assert world.verified.count((MANAGER, world.manager_digest("0.3.0"), "v0.3.0")) == 2


def test_a_window_that_handed_over_starts_no_new_run(world, monkeypatch):
    """Between the hand-over and the window's exit a run would be cut mid-way. Every change is refused with one fixed
    answer that names the window, the update's own claim is over, and /api/busy goes on saying so."""
    from steward_manager.runs import Busy, Replaced
    in_a_window(world, monkeypatch)
    world.offer()
    u = updater(world)
    u.run("0.3.0")
    assert u.progress()["window"] == "replaced" and not world.deps.runs.active()
    for who in ("start", "backups", "update", "restore", "phone", "ask", "models", "adopt", "restore_folder"):
        with pytest.raises(Replaced) as refused:
            world.deps.runs.take(who)
        assert isinstance(refused.value, Busy) and refused.value.who == "window"
    with pytest.raises(Replaced):
        world.deps.runs.take("start", stopping=True)
    assert not world.deps.runs.active()
    for path in ("/api/start", "/api/stop", "/api/phone/on"):
        r = world.client.post(path, headers=world.write_headers)
        assert (r.status_code, r.json()) == (409, {"error": "busy", "who": "window"}), path
    assert world.client.get("/api/busy", headers=world.write_headers).json()["who"] == "window"


def test_a_window_that_kept_its_place_goes_on_taking_runs(world, monkeypatch):
    in_a_window(world, monkeypatch)
    world.offer()
    world.docker.fail_on("POST", "/containers/[^/]+/rename", 500, "it broke")
    u = updater(world)
    u.run("0.3.0")
    assert u.progress()["window"] == "kept"
    world.deps.runs.take("start").end()
    assert world.client.get("/api/busy", headers=world.write_headers).json()["who"] is None


def test_when_the_hand_over_fails_the_update_is_still_done_and_the_line_is_offered(world, monkeypatch):
    idle = in_a_window(world, monkeypatch)
    world.offer()
    world.docker.fail_on("POST", "/containers/[^/]+/rename", 500, "it broke")
    u = updater(world)
    u.run("0.3.0")
    p = u.progress()
    assert (p["phase"], p["window"], p["error"]) == ("done", "kept", None)
    pin = f"{MANAGER}:0.3.0@{world.manager_digest('0.3.0')}"
    assert p["next_line"].endswith(f" {pin} python -m steward_manager launch")
    assert idle.left == [] and set(windows(world)) == {"steward-manager"}
    assert read_install(world.state).release_tag == "v0.3.0" and world.project_digest() == world.new_digest


def test_a_hand_over_that_raises_is_a_window_kept(world, monkeypatch):
    from steward_manager import window
    idle = in_a_window(world, monkeypatch)
    world.offer()

    def broken(*args, **kw):
        raise RuntimeError("anything")
    monkeypatch.setattr(window, "hand_over", broken)
    u = updater(world)
    u.run("0.3.0")
    p = u.progress()
    assert (p["phase"], p["window"]) == ("done", "kept") and p["next_line"] and idle.left == []


def test_without_a_window_it_can_find_the_update_keeps_the_window_and_the_line(world):
    """Under pytest, and in a window started by hand under another name: nothing is made."""
    world.offer()
    u = updater(world)
    u.run("0.3.0")
    p = u.progress()
    assert (p["phase"], p["window"]) == ("done", "kept") and p["next_line"]
    assert world.calls == HAPPY and named_creates(world) == []
    # A window opened later doesn't know what the last one did, and offers the line from the journal.
    later = Updater(world.deps).progress()
    assert later["window"] is None and later["next_line"] == p["next_line"]


def test_a_rollback_never_hands_over(world, monkeypatch):
    idle = in_a_window(world, monkeypatch)
    world.offer()
    world.new_steward_healthy = False
    u = updater(world)
    u.run("0.3.0")
    p = u.progress()
    assert (p["phase"], p["window"], p["next_line"]) == ("rolled_back", None, None)
    assert named_creates(world) == [] and world.docker.renamed == [] and idle.left == []
    assert set(windows(world)) == {"steward-manager"}
    assert world.calls.count("verify:steward-manager:v0.3.0") == 1


@pytest.mark.parametrize("error", ["offline", "not_signed", "backup"])
def test_an_update_that_was_abandoned_never_hands_over(world, monkeypatch, error):
    idle = in_a_window(world, monkeypatch)
    world.offer()
    if error == "offline":
        world.offline = True
    elif error == "not_signed":
        world.verify_ok = False
    else:
        world.backup_answer = (1, b"", b"it broke")
    u = updater(world)
    u.run("0.3.0")
    assert u.progress()["phase"] == "abandoned" and u.progress()["window"] is None
    assert named_creates(world) == [] and world.docker.renamed == [] and idle.left == []


def test_an_adopted_installs_window_is_never_replaced(world, monkeypatch):
    from steward_manager import targets
    idle = in_a_window(world, monkeypatch)
    world.offer()
    c = Container(id="a" * 64, image="ghcr.io/steward-money/steward:0.1.2", labels={}, state="running", mounts=(),
                  name="steward-steward-1", image_id="sha256:" + "6" * 64)
    monkeypatch.setattr(targets, "current", lambda deps: targets.Target(kind="adopted", container=c, paths=None,
                                                                        caps=frozenset()))
    u = updater(world)
    u.run("0.3.0")
    assert world.journal()["error"] == "not_current" and u.progress()["window"] is None
    assert named_creates(world) == [] and world.docker.renamed == [] and idle.left == []
    assert set(windows(world)) == {"steward-manager"}


def test_a_resumed_update_that_finishes_hands_over_too(world, monkeypatch):
    world.offer()
    updater(world).run("0.3.0")
    idle = in_a_window(world, monkeypatch)
    cut = world.journal() | {"phase": "starting"}          # the window closed while the new Steward was starting
    (world.state / JOURNAL_FILE).write_text(json.dumps(cut) + "\n")
    u = updater(world)
    u.resume()
    assert (u.progress()["phase"], u.progress()["window"]) == ("done", "replaced") and idle.left == [120]
    assert set(windows(world)) == {"steward-manager", "steward-manager-previous"}


# Project 8: a full disk and a signature that couldn't be checked

@pytest.mark.parametrize("full", ["steward-manager", "steward"])
def test_an_update_that_runs_out_of_disk_changes_nothing_and_says_so(world, full):
    world.offer()
    real, lines = world.deps.engine.pull, world.docker.pull_lines

    def pull(repo, digest, on_progress):
        world.docker.pull_lines = lines
        if repo.endswith("/" + full):
            world.docker.full_disk()
        return real(repo, digest, on_progress)
    world.deps.engine.pull = pull
    u = updater(world)
    u.run("0.3.0")
    nothing_changed(world)
    assert world.journal()["error"] == "disk_full" and u.progress()["error"] == "disk_full"
    assert not {i for i in world.docker.images if "steward-manager" in i or world.new_digest in i}


def test_an_update_download_that_fails_any_other_way_is_still_a_download_that_failed(world):
    world.offer()
    world.docker.pull_lines = [{"error": "Get https://ghcr.io/v2/: dial tcp: no route to host"}]
    updater(world).run("0.3.0")
    nothing_changed(world)
    assert world.journal()["error"] == "download"


@pytest.mark.parametrize("refused", ["steward-manager", "steward"])
def test_an_update_whose_signature_couldnt_be_checked_changes_nothing_and_says_so(world, refused):
    world.offer()
    real = world._verify

    def verify(image, digest, tag):
        real(image, digest, tag)
        if image.endswith("/" + refused):
            from steward_manager.verify import NotSigned
            world.registry.answer_with(httpx2.Response(503), on="/tags/list")
            raise NotSigned("no")
    world.deps.verify = verify
    u = updater(world)
    u.run("0.3.0")
    nothing_changed(world)
    assert world.journal()["error"] == "unchecked" and u.progress()["error"] == "unchecked"
    assert f"pull:{refused}" not in world.calls
    assert not {i for i in world.docker.images if "steward-manager" in i or world.new_digest in i}
