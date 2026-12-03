"""Finding a Steward the manager didn't make (simple install 3a). The manager refuses to set up beside one: adopting it
is project 3b. The worlds are the layouts in deploy/compose.yml (the hand install), deploy/nas/compose.yml and
deploy/compose.demo.yml, held by FakeDocker."""
import pytest

from steward_manager.engine import Engine
from steward_manager.existing import DATA_VOLUMES, STEWARD_IMAGE_RE, Existing, Found, find
from steward_manager.project import GATEWAY_VOLUMES, LABEL, TAILSCALE_VOLUME, VOLUME, Install, write_install
from tests.manager_fakes import GATEWAY_ID, TAILSCALE_ID

DIGEST = "sha256:" + "d" * 64
OWN = Install(release_tag="v0.2.0", steward_digest=DIGEST, created_at="2026-11-24T10:00:00Z",
              verified_at="2026-11-24T10:00:05Z")
RELEASE = "ghcr.io/steward-money/steward:0.1.2"
TAILSCALE = "tailscale/tailscale:v1.104.1@sha256:" + "8" * 64
SOURCE = {"org.opencontainers.image.source": "https://github.com/steward-money/steward"}   # on every release image


def _compose(project: str, service: str) -> dict:
    return {"com.docker.compose.project": project, "com.docker.compose.service": service,
            "com.docker.compose.container-number": "1"}


def _volume_mount(name: str, at: str = "/data") -> dict:
    return {"Type": "volume", "Name": name, "Source": f"/var/lib/docker/volumes/{name}/_data", "Destination": at}


def _bind(source: str, at: str = "/data") -> dict:
    return {"Type": "bind", "Source": source, "Destination": at}


def _manager(d) -> None:
    """The manager itself, as its pasted `docker run` starts it, with the labels every release image carries."""
    d.add_container("m" * 64, "ghcr.io/steward-money/steward-manager:0.2.0", names=("steward-manager",), labels=SOURCE,
                    mounts=(_bind("/var/run/docker.sock", "/var/run/docker.sock"), _volume_mount("steward-manager", "/state")))
    d.add_volume("steward-manager")


def _hand_install(d) -> None:
    """deploy/compose.yml as docs/quickstart/install.md runs it, with STEWARD_DATA_VOLUME=steward-data."""
    d.add_container("a" * 64, RELEASE, names=("steward-steward-1",), labels=_compose("steward", "steward"),
                    mounts=(_volume_mount("steward_steward-data"),))
    d.add_volume("steward_steward-data", {"com.docker.compose.project": "steward", "com.docker.compose.volume": "steward-data"})


def _own_install(d) -> None:
    """What the manager's own project runs: the label from compose.manager.yml on the same layout."""
    d.add_container("b" * 64, f"ghcr.io/steward-money/steward@{DIGEST}", names=("steward-steward-1",),
                    labels=_compose("steward", "steward") | {LABEL: "1"}, mounts=(_volume_mount(VOLUME),))
    d.add_volume(VOLUME, {"com.docker.compose.project": "steward", "com.docker.compose.volume": "steward-data"})


def _world(name: str, d) -> None:
    _manager(d)
    if name == "hand_install":
        _hand_install(d)
    elif name == "nas_layout":
        # deploy/nas/compose.yml's image and bind mount, run here outside a project named steward.
        d.add_container("c" * 64, "steward:0.1.2", names=("steward",), mounts=(_bind("/volume1/docker/steward/data"),))
    elif name == "bind_mount_install":
        d.add_container("a" * 64, RELEASE, names=("steward-steward-1",), labels=_compose("steward", "steward"),
                        state="exited", mounts=(_bind("/home/alex/steward/data"),))
    elif name == "volume_left_behind":
        d.add_volume("steward_steward-data", {"com.docker.compose.project": "steward"})
    elif name == "own_install":
        _own_install(d)
    elif name == "own_install_with_sidecar":
        _own_install(d)
        d.add_sidecar()           # compose.manager.yml labels the tailscale service too, once phone access is on
    elif name == "sidecar_and_state_volume_without_a_record":
        # deploy/compose.yml's tailscale profile run by hand: the project named steward, no manager label.
        d.add_container("7" * 64, TAILSCALE, names=("steward-tailscale-1",), labels=_compose("steward", "tailscale"),
                        mounts=(_volume_mount("steward_tailscale-state", "/var/lib/tailscale"),))
        d.add_volume("steward_tailscale-state", {"com.docker.compose.project": "steward",
                                                 "com.docker.compose.volume": "tailscale-state"})
    elif name == "own_record_and_a_hand_install":
        _hand_install(d)          # the record is written by the test; the hand install's volume is the same name
    elif name == "demo_only":
        # deploy/compose.demo.yml: the release image, a throwaway volume at /data.
        d.add_container("e" * 64, RELEASE, names=("steward-demo-steward-1",), labels=_compose("steward-demo", "steward"),
                        mounts=(_volume_mount("steward-demo_demo-data"),))
        d.add_volume("steward-demo_demo-data", {"com.docker.compose.project": "steward-demo"})
    elif name == "caddy":
        # Caddy's official image keeps its certificates at /data; nothing of Steward's.
        d.add_container("1" * 64, "caddy:2", names=("web-caddy-1",), labels=_compose("web", "caddy"),
                        mounts=(_volume_mount("web_caddy_data"),))
        d.add_volume("web_caddy_data", {"com.docker.compose.project": "web"})
    elif name == "volume_other_project":
        # deploy/compose.yml run from a folder named mysteward: compose names its data volume after the project.
        d.add_volume("mysteward_steward-data", {"com.docker.compose.project": "mysteward",
                                                "com.docker.compose.volume": "steward-data"})
    elif name == "volume_labelled_only":
        d.add_volume("books", {"com.docker.compose.project": "money", "com.docker.compose.volume": "steward-data"})
    elif name == "source_labelled_local_build":
        # Steward built here from a clone, under another image name, its books in a folder not named steward.
        d.add_container("3" * 64, "books:dev", names=("steward-dev",), labels=SOURCE,
                        mounts=(_bind("/home/alex/books/data"),))
    elif name == "runner_left_behind":
        # A runner the manager made, borrowing its own Steward's mounts, as a crash might leave it.
        d.add_container("4" * 64, "sha256:" + "6" * 64, names=("brave_kit",), labels={"app.stewardmoney.runner": "1"},
                        state="exited", mounts=(_volume_mount("steward_steward-data"),))
    elif name == "vaultwarden":
        # Vaultwarden's compose example: ./vw-data bind-mounted at /data.
        d.add_container("2" * 64, "vaultwarden/server:latest", names=("vaultwarden",),
                        mounts=(_bind("/home/alex/vaultwarden/vw-data"),))


@pytest.mark.parametrize("world, own, foreign", [
    ("nothing", False, ()),
    ("hand_install", False, (("container", "steward-steward-1", "project"), ("volume", "steward_steward-data", "volume"))),
    ("nas_layout", False, (("container", "steward", "image"),)),
    ("bind_mount_install", False, (("container", "steward-steward-1", "project"),)),
    ("volume_left_behind", False, (("volume", "steward_steward-data", "volume"),)),
    ("own_install", True, ()),
    ("own_install_with_sidecar", True, ()),
    ("sidecar_and_state_volume_without_a_record", False, (("container", "steward-tailscale-1", "project"),
                                                          ("volume", "steward_tailscale-state", "volume"))),
    ("own_record_and_a_hand_install", True, (("container", "steward-steward-1", "project"),)),
    ("demo_only", False, ()),
    ("caddy", False, ()),
    ("vaultwarden", False, ()),
    ("volume_other_project", False, (("volume", "mysteward_steward-data", "volume"),)),
    ("volume_labelled_only", False, (("volume", "books", "volume"),)),
    ("source_labelled_local_build", False, (("container", "steward-dev", "image"),)),
    ("runner_left_behind", False, ()),
    ("manager_only", False, ())])
def test_find_tells_an_install_of_its_own_from_anyone_elses(fake_docker, tmp_path, world, own, foreign):
    if world != "nothing":
        _world(world, fake_docker)
    if own:
        write_install(tmp_path, OWN)
    found = find(Engine(fake_docker.transport), tmp_path)
    assert found == Existing(own=OWN if own else None, foreign=tuple(Found(*f) for f in foreign))


def test_without_its_record_even_its_own_volume_is_someone_elses(fake_docker, tmp_path):
    _own_install(fake_docker)
    assert find(Engine(fake_docker.transport), tmp_path).foreign == (Found("volume", VOLUME, "volume"),)


def test_the_sidecar_and_its_volume_are_this_windows_own(fake_docker, tmp_path):
    _own_install(fake_docker)
    fake_docker.add_sidecar()
    write_install(tmp_path, OWN)
    assert find(Engine(fake_docker.transport), tmp_path).foreign == ()
    (tmp_path / "install.json").unlink()            # without the record, its volumes are someone else's
    assert find(Engine(fake_docker.transport), tmp_path).foreign == (
        Found("volume", VOLUME, "volume"), Found("volume", TAILSCALE_VOLUME, "volume"))
    write_install(tmp_path, OWN)                    # an unlabelled sidecar in its project is someone else's
    fake_docker.containers = [c for c in fake_docker.containers if c["Id"] != TAILSCALE_ID]
    fake_docker.add_container(TAILSCALE_ID, TAILSCALE, names=("steward-tailscale-1",),
                              labels=_compose("steward", "tailscale"))
    assert find(Engine(fake_docker.transport), tmp_path).foreign == (Found("container", "steward-tailscale-1", "project"),)


@pytest.mark.parametrize("image, mounts, why", [
    ("ghcr.io/steward-money/steward-proxy:0.1.2", (), "image"),
    ("ghcr.io/steward-money/steward-gateway@" + DIGEST, (), "image"),
    ("example.org/alex/books:dev", (_volume_mount("steward-data"),), "data"),
    ("example.org/alex/books:dev", (_volume_mount("steward_steward-data"),), "data"),
    ("example.org/alex/books:dev", (_volume_mount("books_steward-data"),), "data"),
    ("example.org/alex/books:dev", (_bind("/srv/steward/data"),), "data"),
    ("example.org/alex/books:dev", (_bind("/home/alex/Steward/data"),), "data"),
    ("example.org/alex/books:dev", (_bind("C:\\Users\\alex\\steward\\data"),), "data")])
def test_a_steward_image_or_stewards_books_at_data_is_someone_elses(fake_docker, tmp_path, image, mounts, why):
    fake_docker.add_container("f" * 64, image, names=("kit",), mounts=mounts)
    assert find(Engine(fake_docker.transport), tmp_path).foreign == (Found("container", "kit", why),)


@pytest.mark.parametrize("mounts", [
    (_volume_mount("books"),), (_volume_mount("minio_data"),), (_volume_mount("steward-data-backup"),),
    (_bind("/srv/books"),), (_bind("/srv/steward/data", "/backup"),), (_volume_mount("steward-data", "/var/data"),)])
def test_other_things_at_data_or_steward_named_mounts_elsewhere_are_not(fake_docker, tmp_path, mounts):
    """Caddy, Vaultwarden, MinIO and others keep their own data at /data: only Steward's books there count."""
    fake_docker.add_container("f" * 64, "example.org/alex/books:dev", names=("kit",), mounts=mounts)
    assert find(Engine(fake_docker.transport), tmp_path).foreign == ()


def test_a_volume_named_like_stewards_data_is_someone_elses_whatever_its_labels(fake_docker, tmp_path):
    fake_docker.add_volume("steward-data")
    fake_docker.add_volume("steward_caddy-data", {"com.docker.compose.project": "steward"})
    fake_docker.add_volume("unrelated")
    assert find(Engine(fake_docker.transport), tmp_path).foreign == (
        Found("volume", "steward-data", "volume"), Found("volume", "steward_caddy-data", "volume"))


@pytest.mark.parametrize("image, matches", [
    ("steward:0.1.2", True), ("steward", True), ("ghcr.io/steward-money/steward:0.1.2", True),
    ("ghcr.io/steward-money/steward@" + DIGEST, True), ("ghcr.io/steward-money/steward-proxy:0.1.2", True),
    ("steward-gateway-cuda:local", False), ("ghcr.io/steward-money/steward-manager:0.2.0", False),
    ("steward-manager", False), ("alex/stewardship:1", False), ("not-steward:1", False)])
def test_the_steward_image_pattern(image, matches):
    assert bool(STEWARD_IMAGE_RE.search(image)) is matches


def test_the_data_volumes_are_composes_name_and_the_bare_one():
    assert DATA_VOLUMES == {VOLUME, "steward-data"}


def test_the_gateway_ollama_and_their_volumes_are_this_windows_own(fake_docker, tmp_path):
    """Review focus 2: the window closes, or Docker restarts, at any step of adding Ask; the line pasted again finds
    the gateway, Ollama, the one-shot pull and their four volumes as its own, never as another Steward."""
    _own_install(fake_docker)
    _manager(fake_docker)
    fake_docker.add_gateway()
    fake_docker.add_ollama()
    fake_docker.add_pull("qwen3.5:9b-q4_K_M", b"pulling manifest\n")
    write_install(tmp_path, OWN)
    assert {v["Name"] for v in fake_docker.volumes} >= set(GATEWAY_VOLUMES)
    assert find(Engine(fake_docker.transport), tmp_path).foreign == ()
    for c in fake_docker.containers:                # stopped, or half way, they are still its own
        c["State"] = "exited"
    assert find(Engine(fake_docker.transport), tmp_path).foreign == ()


def test_gateway_volumes_without_a_record_are_someone_elses(fake_docker, tmp_path):
    _own_install(fake_docker)
    fake_docker.add_gateway()
    fake_docker.add_ollama()
    assert find(Engine(fake_docker.transport), tmp_path).foreign == (
        Found("volume", VOLUME, "volume"), *(Found("volume", v, "volume") for v in GATEWAY_VOLUMES))
    write_install(tmp_path, OWN)                    # an unlabelled gateway in its project is someone else's
    fake_docker.containers = [c for c in fake_docker.containers if c["Id"] != GATEWAY_ID]
    fake_docker.add_container(GATEWAY_ID, "ghcr.io/steward-money/steward-gateway:0.1.2", names=("steward-gateway-1",),
                              labels=_compose("steward", "gateway"))
    assert find(Engine(fake_docker.transport), tmp_path).foreign == (Found("container", "steward-gateway-1", "project"),)


def test_the_three_window_containers_never_count_as_someone_elses_steward(fake_docker, tmp_path):
    """The setup window, and the two names it passes through when an update hands over to its successor."""
    for n, name in enumerate(("steward-manager", "steward-manager-next", "steward-manager-previous")):
        fake_docker.add_container(str(n) * 64, "ghcr.io/steward-money/steward-manager@sha256:" + str(n) * 64,
                                  names=(name,), labels=SOURCE | {"app.stewardmoney.window": "1"},
                                  state="running" if n == 0 else "exited",
                                  mounts=(_bind("/var/run/docker.sock", "/var/run/docker.sock"),
                                          _volume_mount("steward-manager", "/state")))
    fake_docker.add_volume("steward-manager")
    assert find(Engine(fake_docker.transport), tmp_path) == Existing(own=None, foreign=())
    write_install(tmp_path, OWN)
    assert find(Engine(fake_docker.transport), tmp_path).foreign == ()
