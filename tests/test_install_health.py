"""The card on Home for whoever looks after Steward (simple install, project 8, Task 11): what it says, when, and that
nothing it says is made up. Every line is a function of stored facts, and the card asks nothing of the network."""
import socket
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from hypothesis import given
from hypothesis import strategies as st

from steward.books.service import create_book
from steward.db.directory_models import DirectoryMeta
from steward.services import install_health as ih
from steward.services.install_health import (AGE_DAYS, CAN_WAIT, LATER, LATER_DAYS, NOTES, SYNCED, TS_MACHINES, bring_back,
                                             lines, newer, put_off)
from steward.services.window_notice import Notice, store
from tests.factories import make_person

NOW = datetime(2026, 11, 28, 12, tzinfo=timezone.utc)
T = date(2026, 11, 28)
BASE = dict(managed=True, version="0.2.0", released=date(2026, 11, 20), today=T, notice=None, spare_shown=True,
            backup_dir_set=True, backups_shown="C:\\Users\\alex\\OneDrive\\Documents\\Steward backups", later={})
PW = "pw-one-two-3"


def keys(**kw):
    return [line.key for line in lines(**(BASE | kw))]


def test_the_numbers_and_names_are_these():
    assert (AGE_DAYS, LATER_DAYS, ih.EXPIRY_SOON_DAYS, LATER) == (60, 30, 30, "install_health_later")
    assert SYNCED == ("onedrive", "dropbox", "google drive", "icloud")
    assert CAN_WAIT == frozenset({"spare_key", "update", "age", "backups_here"})
    assert NOTES.format(version="0.3.0") == "https://github.com/steward-money/steward/releases/tag/v0.3.0"
    assert TS_MACHINES == "https://login.tailscale.com/admin/machines"


def test_with_nothing_to_say_there_is_no_line():
    assert keys() == []


def test_a_hand_install_gets_no_card():
    assert keys(managed=False, spare_shown=False, backup_dir_set=False, notice=Notice(NOW, "0.3.0", date(2026, 11, 1))) == []


def test_a_newer_release_the_window_verified_is_said_once_per_release():
    n = Notice(NOW, "0.3.0", None)
    assert keys(notice=n) == ["update"] and keys(notice=n, later={"update": "0.3.0"}) == []
    assert keys(notice=Notice(NOW, "0.4.0", None), later={"update": "0.3.0"}) == ["update"]
    (line,) = lines(**(BASE | {"notice": n}))
    assert (line.text, line.action, line.link, line.link_text, line.can_wait) == (
        "Steward 0.3.0 is out.", "window", NOTES.format(version="0.3.0"), "What's new", True)


@pytest.mark.parametrize("told", ["0.2.0", "0.1.9", "0.2", "x", "0.2.0.1", "0.٣.0"])
def test_a_release_that_isnt_newer_is_never_said(told):
    assert not newer(told, "0.2.0")
    assert keys(notice=Notice(NOW, told, None)) == []


def test_newer_compares_whole_numbers_not_text():
    assert newer("0.10.0", "0.9.0") and newer("1.0.0", "0.99.99") and not newer("0.2.0", "0.10.0")
    assert not newer("0.2.0", "garbage")


def test_a_release_candidate_is_below_its_own_final_release_and_is_never_the_one_said():
    """An install of 0.2.0-rc.1 is told 0.2.0 is out. Only the version running may be a candidate."""
    assert newer("0.2.0", "0.2.0-rc.1") and newer("0.3.0", "0.2.0-rc.1") and newer("0.2.1", "0.2.0-rc.2")
    assert not newer("0.1.9", "0.2.0-rc.1") and not newer("0.2.0", "0.2.1-rc.1")
    for told in ("0.2.0-rc.2", "0.3.0-rc.1"):                       # a candidate is never offered
        assert not newer(told, "0.2.0-rc.1") and not newer(told, "0.2.0")
    for running in ("0.2.0-", "0.2.0-rc_1", "0.2.0-rc.1-x", "0.2-rc.1", "-rc.1", "0.2.0-" + "a" * 25, "0.2.0-rc.١"):
        assert not newer("0.9.0", running), running
    assert keys(version="0.2.0-rc.1", notice=Notice(NOW, "0.2.0", None)) == ["update"]


def test_after_sixty_days_steward_says_its_age_and_never_beside_an_update():
    assert keys(today=date(2027, 1, 19)) == ["age"] and keys(today=date(2027, 1, 18)) == []
    (line,) = lines(**(BASE | {"today": date(2027, 1, 19)}))
    assert line.text == "This Steward is from November 2026. The setup window can check for a newer one."
    assert (line.action, line.can_wait) == ("window", True)
    assert keys(today=date(2027, 1, 19), notice=Notice(NOW, "0.3.0", None)) == ["update"]
    assert keys(today=date(2027, 1, 19), later={"age": "0.2.0"}) == []
    assert keys(today=date(2027, 1, 19), later={"age": "0.1.0"}) == ["age"]


def test_the_age_names_no_year_in_the_year_it_was_released():
    (line,) = lines(**(BASE | {"released": date(2026, 9, 3), "today": date(2026, 11, 28)}))
    assert line.text == "This Steward is from September. The setup window can check for a newer one."


def test_a_skipped_spare_key_comes_back_a_month_after_later():
    later = put_off({}, "spare_key", today=T, version="0.2.0", notice=None)
    assert later == {"spare_key": "2026-12-28"}
    assert keys(spare_shown=False, later=later) == []
    assert keys(spare_shown=False, later=later, today=date(2026, 12, 28)) == ["spare_key"]
    assert keys(spare_shown=False, later=bring_back(later, "spare_key")) == ["spare_key"]
    assert keys(spare_shown=False, later={"spare_key": "soon"}) == ["spare_key"]       # a date it can't read hides nothing


def test_a_saved_spare_key_says_nothing():
    assert keys(spare_shown=True, later={}) == []


def test_put_off_remembers_what_hides_each_line_and_bring_back_forgets_it():
    n = Notice(NOW, "0.3.0", None)
    assert put_off({}, "update", today=T, version="0.2.0", notice=n) == {"update": "0.3.0"}
    assert put_off({}, "age", today=T, version="0.2.0", notice=None) == {"age": "0.2.0"}
    assert put_off({"age": "0.1.0"}, "backups_here", today=T, version="0.2.0", notice=None) == {"age": "0.1.0", "backups_here": "1"}
    assert bring_back({"age": "0.2.0", "update": "0.3.0"}, "age") == {"update": "0.3.0"}
    assert bring_back({}, "age") == {}


def test_the_dict_given_is_never_changed():
    before = {"age": "0.1.0"}
    put_off(before, "backups_here", today=T, version="0.2.0", notice=None)
    bring_back(before, "age")
    assert before == {"age": "0.1.0"}


def test_backups_inside_docker_and_a_sign_out_can_never_be_put_off():
    for key in ("backups_inside", "phone"):
        with pytest.raises(ValueError):
            put_off({}, key, today=T, version="0.2.0", notice=None)
    with pytest.raises(ValueError):
        put_off({}, "update", today=T, version="0.2.0", notice=None)          # nothing to put off


def test_backups_inside_docker_are_said_whenever_no_folder_is_chosen():
    (line,) = lines(**(BASE | {"backup_dir_set": False}))
    assert (line.key, line.action, line.can_wait) == ("backups_inside", "window", False)
    assert line.text == "Backups are kept inside Docker, beside your books. Choose a folder in Steward's setup window."
    assert keys(backup_dir_set=False, later={"backups_here": "1", "spare_key": "2099-01-01"}) == ["backups_inside"]


@pytest.mark.parametrize("shown, said", [("C:\\Users\\alex\\Documents\\Steward backups", True), ("D:\\Dropbox\\Steward", False),
                                         ("C:\\Users\\alex\\OneDrive - Home\\Documents\\Steward backups", False),
                                         ("/Users/alex/Library/Mobile Documents/iCloud Drive/x", False),
                                         ("G:\\My Drive\\Google DRIVE\\x", False)])
def test_a_folder_on_this_computer_only_is_said_so(shown, said):
    got = lines(**(BASE | {"backups_shown": shown}))
    assert [line.key for line in got] == (["backups_here"] if said else [])
    if said:
        assert got[0].text == f"Backups are in {shown}, on this computer. Keep a copy somewhere else too."
        assert (got[0].action, got[0].can_wait) == (None, True)
    assert keys(backups_shown=shown, later={"backups_here": "1"}) == []


LAST_LOOKED = "When Steward's setup window last looked, Tailscale was due to sign this computer out on {day}. "
READS_AGAIN = "Reach it from your phone step reads the date again."


@pytest.mark.parametrize("expires, day", [(date(2026, 12, 20), "December 20"), (date(2026, 11, 20), "November 20"),
                                           (date(2026, 11, 28), "November 28"), (date(2026, 12, 28), "December 28"),
                                           (date(2026, 12, 29), None), (date(2027, 3, 1), None)])
def test_the_sign_out_date_is_said_a_month_ahead_and_after(expires, day):
    got = lines(**(BASE | {"notice": Notice(NOW, None, expires)}))
    if day is None:
        assert got == []
        return
    (line,) = got
    assert line.key == "phone" and line.text.startswith(LAST_LOOKED.format(day=day)) and not line.can_wait
    assert line.action == "window" and line.text.endswith(READS_AGAIN)
    if expires < NOW.date():
        assert line.text == (LAST_LOOKED.format(day=day) + "If phones can't reach Steward, turn phone access on again "
                             "in the setup window. Its " + READS_AGAIN)
        assert line.link is None
    else:
        assert line.text == (LAST_LOOKED.format(day=day) + "Phones stop reaching Steward then, unless key expiry is "
                             "turned off for steward in Tailscale's admin console. The setup window's " + READS_AGAIN)
        assert (line.link, line.link_text) == (TS_MACHINES, "Tailscale's admin console")


@pytest.mark.parametrize("expires", [date(2026, 11, 20), date(2026, 12, 20)])
def test_the_sign_out_date_is_what_the_window_last_read_never_a_present_fact(expires):
    """The window reads the date only while its phone step is open or a phone run goes, so Steward can hold a date
    Tailscale no longer has (key expiry turned off since, or the computer signed in again). The line says whose
    reading it is and how to have it read again, and never that Tailscale signed the computer out or that phones
    can't reach Steward."""
    (line,) = lines(**(BASE | {"notice": Notice(NOW, None, expires)}))
    assert line.text.startswith("When Steward's setup window last looked, ") and line.action == "window"
    for said_as_fact in ("Tailscale signs this computer out", "Tailscale signed this computer out",
                         "so phones can't reach Steward"):
        assert said_as_fact not in line.text
    assert "reads the date again" in line.text


def test_the_lines_come_in_this_order():
    n = Notice(NOW, "0.3.0", date(2026, 12, 1))
    assert keys(notice=n, backup_dir_set=False, spare_shown=False) == ["phone", "backups_inside", "spare_key", "update"]
    assert keys(notice=n, spare_shown=False, backups_shown="C:\\x") == ["phone", "spare_key", "update", "backups_here"]


@given(managed=st.booleans(), spare=st.booleans(), dir_set=st.booleans(),
       days=st.integers(0, 400), version=st.sampled_from(["0.1.2", "0.2.0", "1.0.0"]),
       told=st.one_of(st.none(), st.sampled_from(["0.1.2", "0.3.0", "2.0.0"])),
       expires=st.one_of(st.none(), st.integers(-60, 90)),
       shown=st.sampled_from(["C:\\Docs", "D:\\Dropbox\\x", "~/OneDrive"]),
       later=st.dictionaries(st.sampled_from(["spare_key", "update", "age", "backups_here", "junk"]),
                             st.sampled_from(["1", "0.2.0", "0.3.0", "2026-12-01", "2027-06-01", "x"])))
def test_every_line_is_backed_by_a_stored_fact(managed, spare, dir_set, days, version, told, expires, shown, later):
    released = date(2026, 6, 1)
    today = released + timedelta(days=days)
    notice = Notice(NOW, told, None if expires is None else today + timedelta(days=expires))
    got = {line.key: line for line in lines(managed=managed, version=version, released=released, today=today, notice=notice,
                                            spare_shown=spare, backup_dir_set=dir_set, backups_shown=shown, later=later)}
    if not managed:
        assert got == {}
        return

    def digits(v):
        return tuple(int(p) for p in v.split("."))
    assert ("phone" in got) == (expires is not None and expires <= 30)
    assert ("backups_inside" in got) == (not dir_set)
    try:
        hidden = date.fromisoformat(later["spare_key"]) > today
    except (KeyError, ValueError):
        hidden = False
    assert ("spare_key" in got) == (not spare and not hidden)
    update = told is not None and digits(told) > digits(version) and later.get("update") != told
    assert ("update" in got) == update
    assert ("age" in got) == (not update and days >= AGE_DAYS and later.get("age") != version)
    assert ("backups_here" in got) == (dir_set and not any(w in shown.lower() for w in SYNCED) and "backups_here" not in later)
    assert all(line.can_wait == (line.key in CAN_WAIT) for line in got.values())
    order = ("phone", "backups_inside", "spare_key", "update", "age", "backups_here")
    assert list(got) == [k for k in order if k in got]


# --- the routes -------------------------------------------------------------------------------------------------


def signed_in(app, username: str) -> TestClient:
    c = TestClient(app, base_url="http://localhost")
    assert c.post("/api/auth/login", json={"username": username, "password": PW}).status_code == 200
    kept = dict(c.cookies.items())
    c.cookies.clear()
    for name, value in kept.items():
        c.cookies.set(name, value)
    return c


@pytest.fixture
def people(client, books, ddb, ours):
    mom = create_book(books, ddb, name="Mom", kind="parent", owner_labels=["Lee"])
    make_person(ddb, "alex", [(ours.id, "manager")])
    make_person(ddb, "kit", [(ours.id, "viewer")])
    make_person(ddb, "robin", [(mom.id, "manager")])


@pytest.fixture
def manager_client(app, people):
    return signed_in(app, "alex")


def test_only_someone_who_manages_the_install_reads_or_changes_it(app, people):
    for who in ("kit", "robin"):
        c = signed_in(app, who)
        assert c.get("/api/install-health").status_code == 404
        assert c.put("/api/install-health/later", json={"key": "age", "later": True}).status_code == 404
    assert signed_in(app, "alex").get("/api/install-health").status_code == 200
    assert TestClient(app, base_url="http://localhost").get("/api/install-health").status_code == 401


def test_a_hand_install_has_no_card(manager_client):
    assert manager_client.get("/api/install-health").json() == {"managed": False, "here": True, "lines": []}


def _managed(app, ddb, **notice):
    app.state.settings = app.state.settings.model_copy(update={"setup_window": True})
    if notice:
        store(ddb, Notice(datetime(2026, 10, 30, 18, tzinfo=timezone.utc), notice.get("update"), notice.get("phone_expires")))


def test_a_window_install_says_backups_are_inside_docker_and_that_the_spare_key_is_unsaved(app, ddb, manager_client):
    _managed(app, ddb)
    got = manager_client.get("/api/install-health").json()
    assert got["managed"] is True and got["here"] is True
    assert [line["key"] for line in got["lines"]] == ["backups_inside", "spare_key"]
    assert got["lines"][0] == {"key": "backups_inside", "action": "window", "link": None, "link_text": None, "can_wait": False,
                               "text": "Backups are kept inside Docker, beside your books. Choose a folder in Steward's setup window."}


def test_here_is_false_from_another_computer(app, ddb, people):
    _managed(app, ddb)
    c = TestClient(app, base_url="https://nas.tail1234.ts.net")
    assert c.post("/api/auth/login", json={"username": "alex", "password": PW}).status_code == 200
    assert c.get("/api/install-health").json()["here"] is False


def test_later_and_undo_round_trip_and_take_no_other_key(app, ddb, manager_client):
    _managed(app, ddb)
    put = lambda body: manager_client.put("/api/install-health/later", json=body)   # noqa: E731
    r = put({"key": "spare_key", "later": True})
    assert r.status_code == 200 and [line["key"] for line in r.json()["lines"]] == ["backups_inside"]
    ddb.expire_all()
    assert "spare_key" in ddb.get(DirectoryMeta, LATER).value
    assert [line["key"] for line in manager_client.get("/api/install-health").json()["lines"]] == ["backups_inside"]
    r = put({"key": "spare_key", "later": False})
    assert [line["key"] for line in r.json()["lines"]] == ["backups_inside", "spare_key"]
    assert put({"key": "spare_key", "later": True, "x": 1}).status_code == 422
    assert put({"key": "spare_key"}).status_code == 422
    assert put({"key": "spare_key", "later": "yes"}).status_code == 422
    assert put({"key": 3, "later": True}).status_code == 422
    assert put({"later": True}).status_code == 422


@pytest.mark.parametrize("key", ["phone", "backups_inside", "nonsense"])
def test_a_line_that_cant_wait_cant_be_put_off(app, ddb, manager_client, key):
    _managed(app, ddb, phone_expires=date(2026, 10, 20))
    r = manager_client.put("/api/install-health/later", json={"key": key, "later": True})
    assert r.status_code == 422 and r.json()["error"] == "That line can't be put off."
    assert manager_client.put("/api/install-health/later", json={"key": key, "later": False}).status_code == 422


def test_an_update_put_off_stays_hidden_only_for_that_release(app, ddb, manager_client):
    _managed(app, ddb, update="0.9.0")

    def said(r):
        return [line["key"] for line in r.json()["lines"]]
    assert "update" in said(manager_client.get("/api/install-health"))
    assert "update" not in said(manager_client.put("/api/install-health/later", json={"key": "update", "later": True}))
    store(ddb, Notice(datetime(2026, 10, 30, 18, tzinfo=timezone.utc), "0.9.1", None))
    assert "update" in said(manager_client.get("/api/install-health"))


def test_the_card_asks_nothing_of_the_network(app, ddb, manager_client, monkeypatch):
    _managed(app, ddb, update="0.9.0", phone_expires=date(2026, 11, 15))

    def refuse(*a, **k):
        raise AssertionError("the card reached for the network")
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    assert manager_client.get("/api/install-health").status_code == 200
    assert manager_client.put("/api/install-health/later", json={"key": "update", "later": True}).status_code == 200
