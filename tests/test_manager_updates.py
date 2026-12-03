"""The update check (simple install 3b, Decision 13): at most once a day, only final releases newer than the install,
announced only once that release's steward-manager image verifies, and nothing at all when switched off. ghcr.io,
Docker and cosign are the fakes in tests/manager_fakes.py."""
import json
from datetime import datetime, timedelta, timezone

from hypothesis import given
from hypothesis import strategies as st

from steward_manager import targets, updates
from steward_manager.engine import Container
from steward_manager.project import Install, write_install
from steward_manager.updates import (CHECKED_FILE, EVERY, FINAL, MANAGER_IMAGE, NOTES, SETTINGS_FILE, Notice, check,
                                     enabled, installed_version, newest, set_enabled)
from tests.waiting import wait_until

NOW = datetime(2026, 11, 25, 9, 30, tzinfo=timezone.utc)
SIG = "sha256-" + "a" * 64 + ".sig"


def installed(world, tag: str = "v0.2.0") -> None:
    """The manager's own install of `tag`, with Steward running."""
    write_install(world.state, Install(tag, world.digest, "2026-11-25T09:00:00Z", "2026-11-25T09:00:00Z"))
    world.steward_up()


def offered(world, *tags: str) -> None:
    world.registry.tags["steward-manager"] = list(tags)


def adopted(monkeypatch, version: str | None = "0.1.2") -> None:
    labels = {"org.opencontainers.image.version": version} if version else {}
    c = Container(id="a" * 64, image="ghcr.io/steward-money/steward:0.1.2", labels=labels, state="running",
                  mounts=(), name="steward-steward-1", image_id="sha256:" + "6" * 64)
    monkeypatch.setattr(targets, "current", lambda deps: targets.Target(kind="adopted", container=c, paths=None,
                                                                        caps=frozenset()))


def as_tuple(v: str) -> tuple[int, int, int]:
    return tuple(int(p) for p in FINAL.fullmatch(v).groups())


# What the check sends

def test_the_check_sends_only_registry_requests_about_the_managers_image(world):
    installed(world)
    offered(world, "0.2.0", "0.3.0", "0.3", "latest", SIG)
    assert check(world.deps, now=NOW) == Notice("0.3.0", world.manager_digest("0.3.0"),
                                                "https://github.com/steward-money/steward/releases/tag/v0.3.0")
    assert world.registry.requests, "the check asked ghcr.io"
    for req in world.registry.requests:
        assert req.url.host == "ghcr.io" and req.url.scheme == "https"
        assert req.headers["user-agent"] == "steward-manager"
        assert req.url.path in {"/token", "/v2/steward-money/steward-manager/tags/list"} or \
               req.url.path.startswith("/v2/steward-money/steward-manager/manifests/")
        assert set(req.url.params) <= {"scope", "service", "n", "last"}
        assert not {k for k in req.headers if k.startswith("x-")} and "cookie" not in req.headers
    assert world.verified == [(MANAGER_IMAGE, world.manager_digest("0.3.0"), "v0.3.0")]
    assert MANAGER_IMAGE == "ghcr.io/steward-money/steward-manager"


def test_the_kept_answer_is_the_time_the_version_and_its_digest(world):
    installed(world)
    offered(world, "0.3.0")
    check(world.deps, now=NOW)
    assert json.loads((world.state / CHECKED_FILE).read_text()) == {
        "checked_at": NOW.isoformat(), "version": "0.3.0", "manager_digest": world.manager_digest("0.3.0")}


def test_switched_off_the_check_sends_nothing(world):
    installed(world)
    offered(world, "0.3.0")
    set_enabled(world.state, False)
    assert enabled(world.state) is False
    assert check(world.deps, now=NOW) is None
    assert world.registry.requests == [] and world.verified == []
    got = world.client.get("/api/update").json()
    assert got == {"enabled": False, "checking": False, "notice": None, "by_hand": False}
    assert world.registry.requests == [] and not (world.state / CHECKED_FILE).exists()


def test_switched_off_opening_the_window_on_its_own_install_asks_ghcr_io_nothing(world):
    """The routes the window opens on, with the check off and its own install there: none asks ghcr.io, the download
    size included, since only the Overview of a fresh computer shows that."""
    set_enabled(world.state, False)
    offered(world, "0.3.0")
    installed(world)
    for route in ("/api/state", "/api/update", "/api/update/progress"):
        assert world.client.get(route).status_code == 200
    assert world.registry.requests == [] and world.verified == []


def test_the_check_is_on_until_switched_off_and_back_on(world):
    assert enabled(world.state) is True
    set_enabled(world.state, False)
    set_enabled(world.state, True)
    assert enabled(world.state) is True
    assert json.loads((world.state / SETTINGS_FILE).read_text()) == {"update_check": True}


def test_a_settings_file_that_cant_be_read_keeps_the_check_off(world):
    world.state.mkdir(parents=True, exist_ok=True)
    (world.state / SETTINGS_FILE).write_text('{"update_check": "no"}')
    assert enabled(world.state) is False
    (world.state / SETTINGS_FILE).write_text("not json")
    assert enabled(world.state) is False


def test_at_most_once_a_day(world):
    installed(world)
    offered(world, "0.3.0")
    first = check(world.deps, now=NOW)
    sent = len(world.registry.requests)
    assert first is not None and sent > 0
    assert check(world.deps, now=NOW + EVERY - timedelta(minutes=1)) == first
    assert len(world.registry.requests) == sent and len(world.verified) == 1
    assert check(world.deps, now=NOW + EVERY) == first
    assert len(world.registry.requests) == 2 * sent and len(world.verified) == 2
    assert EVERY == timedelta(hours=24)


def test_a_kept_answer_from_the_future_is_due(world):
    installed(world)
    offered(world, "0.3.0")
    check(world.deps, now=NOW)
    sent = len(world.registry.requests)
    check(world.deps, now=NOW - timedelta(hours=1))     # the clock went back
    assert len(world.registry.requests) == 2 * sent


def test_nothing_newer_is_kept_as_none_and_asked_again_tomorrow(world):
    installed(world, "v0.3.0")
    offered(world, "0.2.0", "0.3.0", "0.3.0-rc.1")
    assert check(world.deps, now=NOW) is None
    assert json.loads((world.state / CHECKED_FILE).read_text()) == {"checked_at": NOW.isoformat(), "version": None}
    assert world.verified == []
    assert not [r for r in world.registry.requests if "/manifests/" in r.url.path]


def test_a_release_whose_signature_fails_is_not_announced(world):
    installed(world)
    offered(world, "0.3.0")
    world.verify_ok = False
    assert check(world.deps, now=NOW) is None
    assert world.verified == [(MANAGER_IMAGE, world.manager_digest("0.3.0"), "v0.3.0")]
    assert json.loads((world.state / CHECKED_FILE).read_text())["version"] is None
    world.client.get("/api/update")
    assert world.client.get("/api/update").json()["notice"] is None


def test_offline_announces_nothing(world):
    installed(world)
    offered(world, "0.3.0")
    world.offline = True
    assert check(world.deps, now=NOW) is None and world.verified == []


def test_after_the_update_the_kept_answer_announces_nothing(world):
    installed(world)
    offered(world, "0.3.0")
    assert check(world.deps, now=NOW) is not None
    installed(world, "v0.3.0")
    assert check(world.deps, now=NOW + timedelta(hours=1)) is None


def test_with_no_install_nothing_is_asked(world):
    offered(world, "0.3.0")
    assert check(world.deps, now=NOW) is None
    assert world.registry.requests == []


# The newest release

def tag_strings():
    part = st.integers(0, 30).map(str)
    final = st.builds(lambda a, b, c: f"{a}.{b}.{c}", part, part, part)
    return st.one_of(final, final.map(lambda v: "0" + v), final.map(lambda v: v + "-rc.1"),
                     st.sampled_from(["latest", "0.3", "1", SIG, "v1.0.0", "1.0.0.0"]), st.text(max_size=12))


def final_versions():
    part = st.integers(0, 30).map(str)
    return st.builds(lambda a, b, c: f"{a}.{b}.{c}", part, part, part)


@given(tags=st.lists(tag_strings()), current=final_versions())
def test_newest_is_the_highest_final_release_above_the_install(tags, current):
    got = newest(tags, current)
    assert got is None or (FINAL.fullmatch(got) and as_tuple(got) > as_tuple(current) and got in tags)
    assert got == newest(list(reversed(tags)), current)
    finals = [t for t in tags if FINAL.fullmatch(t)]
    if got is None:
        assert all(as_tuple(t) <= as_tuple(current) for t in finals)
    else:
        assert all(as_tuple(t) <= as_tuple(got) for t in finals)


def test_ten_sorts_above_nine():
    assert newest(["0.9.0", "0.10.0"], "0.8.0") == "0.10.0"


def test_a_release_candidate_counts_below_its_release():
    assert newest(["0.3.0"], "0.3.0-rc.1") == "0.3.0"
    assert newest(["0.3.0-rc.2", "0.3.1-rc.1"], "0.3.0-rc.1") is None
    assert newest(["0.3.0"], "0.3.0") is None


def test_digits_from_other_scripts_are_not_a_release():
    assert newest(["\u0663.0.0"], "0.2.0") is None
    assert newest(["0.3.0"], "\u0660.2.0") is None


# Which version is installed

def test_the_installed_version_is_the_records_or_the_adopted_images_label(world):
    install = Install("v0.2.0", world.digest, "2026-11-25T09:00:00Z", "2026-11-25T09:00:00Z")
    assert installed_version(None, install) == "0.2.0"
    assert installed_version(None, None) is None
    c = Container(id="a" * 64, image="steward", labels={"org.opencontainers.image.version": "0.1.2"},
                  state="running", mounts=())
    adopted_target = targets.Target(kind="adopted", container=c, paths=None, caps=frozenset())
    assert installed_version(adopted_target, None) == "0.1.2"
    for label in ("latest", "", "0.1", "v0.1.2", "0.1.2 "):
        c2 = Container(id="a" * 64, image="steward", labels={"org.opencontainers.image.version": label},
                       state="running", mounts=())
        assert installed_version(targets.Target(kind="adopted", container=c2, paths=None, caps=frozenset()),
                                 None) is None


# The routes

def test_a_due_check_runs_on_a_thread_and_the_screen_reads_its_answer(world):
    installed(world)
    offered(world, "0.3.0")
    first = world.client.get("/api/update").json()
    assert first == {"enabled": True, "checking": True, "notice": None, "by_hand": False}
    wait_until(lambda: not world.client.get("/api/update").json()["checking"], "the check to finish")
    assert world.client.get("/api/update").json() == {
        "enabled": True, "checking": False, "by_hand": False,
        "notice": {"version": "0.3.0", "notes_url": NOTES.format(version="0.3.0")}}
    assert len(world.verified) == 1


def test_an_adopted_install_is_told_to_update_by_hand(world, monkeypatch):
    adopted(monkeypatch, "0.1.2")
    offered(world, "0.1.2", "0.3.0")
    assert world.client.get("/api/update").json()["by_hand"] is True
    wait_until(lambda: not world.client.get("/api/update").json()["checking"], "the check to finish")
    assert world.client.get("/api/update").json() == {
        "enabled": True, "checking": False, "by_hand": True,
        "notice": {"version": "0.3.0", "notes_url": NOTES.format(version="0.3.0")}}


def test_an_adopted_install_with_no_version_label_is_asked_nothing(world, monkeypatch):
    adopted(monkeypatch, None)
    offered(world, "0.3.0")
    assert world.client.get("/api/update").json() == {"enabled": True, "checking": False, "notice": None,
                                                      "by_hand": True}
    assert world.registry.requests == []


def test_the_settings_route_switches_the_check(world):
    r = world.client.put("/api/settings", json={"update_check": False}, headers=world.write_headers)
    assert r.status_code == 200 and enabled(world.state) is False
    assert world.client.get("/api/update").json()["enabled"] is False
    world.client.put("/api/settings", json={"update_check": True}, headers=world.write_headers)
    assert enabled(world.state) is True


def test_the_settings_route_echoes_nothing(world):
    for body in ({"update_check": "no"}, {"update_check": 0}, {"update_check": None}, {},
                 {"update_check": False, "folder": "C:\\Users\\alex\\Documents"}, ["C:\\Users\\alex\\Documents"]):
        r = world.client.put("/api/settings", json=body, headers=world.write_headers)
        assert (r.status_code, r.json()) == (422, {"error": "bad_body"})
        assert "alex" not in r.text
    assert enabled(world.state) is True and not (world.state / SETTINGS_FILE).exists()


def test_the_settings_route_needs_the_write_headers(world):
    r = world.client.put("/api/settings", json={"update_check": False})
    assert r.status_code == 403 and enabled(world.state) is True


def test_a_kept_answer_that_cant_be_read_is_due(world):
    installed(world)
    offered(world, "0.3.0")
    world.state.mkdir(parents=True, exist_ok=True)
    for kept in ('{"checked_at": "yesterday", "version": null}', "[]",
                 json.dumps({"checked_at": NOW.isoformat(), "version": "0.3.0"}),
                 json.dumps({"checked_at": NOW.replace(tzinfo=None).isoformat(), "version": None})):
        (world.state / CHECKED_FILE).write_text(kept)
        before = len(world.registry.requests)
        check(world.deps, now=NOW + timedelta(minutes=5))
        assert len(world.registry.requests) > before, kept
    assert updates.due(world.state, NOW + timedelta(minutes=6)) is False
