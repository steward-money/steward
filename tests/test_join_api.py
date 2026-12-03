"""Simple install project 5, Task 4: the join routes. A manager makes a one-time link from Book members; whoever opens
it on their phone, at the tailnet address over https, joins with a passkey and no password. Inviting again (a lost
phone) needs the manager's password and signs the person out everywhere. The token appears only in the 201 that made
it: no log line, no other answer."""
import logging
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from steward.api.auth import PASSKEY_ONLY, WRONG
from steward.api.passkeys import EXPIRED, NOT_HERE, UNCHECKED
from steward.app import create_app
from steward.auth import passkeys as pk
from steward.auth import users
from steward.auth.join_links import GONE, PHONE_OFF
from steward.db.directory_models import JoinLink, Passkey, User
from steward.settings import Settings
from tests.factories import login, make_person
from tests.test_passkeys import _fake_verified_registration

TAILNET = "https://steward.tail1234.ts.net"
FORWARDED = {"X-Forwarded-For": "100.64.0.7", "Tailscale-User-Login": "alex@example.com"}
CRED = {"id": "ZmFrZQ", "rawId": "ZmFrZQ"}
PW = "pw-one-two-3"


def app_at(books, monkeypatch, base: str):
    monkeypatch.setenv("STEWARD_BASE_URL", base)
    return create_app(Settings(_env_file=None), books)


@pytest.fixture
def app(settings, books, monkeypatch):
    return app_at(books, monkeypatch, TAILNET)


@pytest.fixture
def alex(ddb, ours):
    return make_person(ddb, "alex", [(ours.id, "manager")])


@pytest.fixture
def phone(app):
    return TestClient(app, base_url=TAILNET, headers=FORWARDED)


@pytest.fixture
def pc(app):
    return TestClient(app, base_url="http://localhost:8420")


def at_pc(pc, username):
    """Signs in at http://localhost. A browser there sends the Secure cookies back over http; httpx doesn't, so they go
    back into the jar without the flag."""
    login(pc, username)
    kept = dict(pc.cookies.items())
    pc.cookies.clear()
    for name, value in kept.items():
        pc.cookies.set(name, value)


@pytest.fixture
def pc_as_alex(pc, alex):
    at_pc(pc, "alex")
    return pc


def make_link(pc, name="Kit", role="viewer"):
    r = pc.post("/api/books/ours/join-links", json={"name": name, "role": role})
    assert r.status_code == 201, r.text
    return r.json()


def token_of(link: dict) -> str:
    return link["link"].split("#", 1)[1]


def options(phone, token, name="Kit"):
    r = phone.post("/api/join/options", json={"token": token, "name": name})
    assert r.status_code == 200, r.text
    return r.json()


def join(phone, token, name, monkeypatch, cred_id=b"cred-1", challenge_id=None):
    cid = challenge_id or options(phone, token, name)["challenge_id"]
    _fake_verified_registration(monkeypatch, cred_id=cred_id)
    return phone.post("/api/join", json={"token": token, "challenge_id": cid, "credential": CRED, "name": name,
                                         "device_label": "Phone"})


def user_named(ddb, name) -> User:
    ddb.rollback()
    return ddb.scalar(select(User).where(User.display_name == name))


def passkeys_of(ddb, user_id) -> list[Passkey]:
    ddb.rollback()
    return list(ddb.scalars(select(Passkey).where(Passkey.user_id == user_id)))


def people(ddb) -> int:
    ddb.rollback()
    return ddb.scalar(select(func.count()).select_from(User))


def test_an_invitee_joins_with_a_passkey_and_no_password(phone, pc_as_alex, ddb, monkeypatch):
    link = make_link(pc_as_alex)
    assert link["link"].startswith(f"{TAILNET}/join#") and (link["name"], link["role"], link["again"]) == (
        "Kit", "viewer", False)
    token = token_of(link)
    assert phone.post("/api/join/check", json={"token": token}).json() == {
        "book": "Ours", "inviter": "Alex", "name": "Kit", "again": False}
    opts = options(phone, token)
    row = ddb.scalar(select(JoinLink))
    assert opts["options"]["user"]["id"] == pk.user_handle(User(id=row.user_id))   # the id the account will have
    assert opts["options"]["rp"]["id"] == "steward.tail1234.ts.net" and opts["options"]["excludeCredentials"] == []
    assert people(ddb) == 1                                                       # options make nobody
    r = join(phone, token, "Kit", monkeypatch, challenge_id=opts["challenge_id"])
    assert (r.status_code, r.json()) == (201, {"book": {"slug": "ours", "name": "Ours"}})
    assert phone.get("/api/auth/me").json()["user"]["password"] is False
    kit = user_named(ddb, "Kit")
    assert kit.id == row.user_id and kit.email is None
    assert [(p.credential_id, p.label) for p in passkeys_of(ddb, kit.id)] == [(b"cred-1", "Phone")]
    assert "__Host-steward_session" in phone.cookies and "__Host-steward_device" in phone.cookies


def test_the_verification_uses_the_base_urls_relying_party(phone, pc_as_alex, monkeypatch):
    token = token_of(make_link(pc_as_alex))
    cid = options(phone, token)["challenge_id"]
    seen = []

    def fake(rp, credential, challenge):
        seen.append(rp)
        return b"cred-1", b"pub-1", 0
    monkeypatch.setattr(pk, "verify_registration", fake)
    r = phone.post("/api/join", json={"token": token, "challenge_id": cid, "credential": CRED, "name": "Kit"})
    assert r.status_code == 201 and seen == [pk.relying_party(TAILNET)]


def test_the_link_is_refused_after_use_and_after_a_day(phone, pc_as_alex, ddb, monkeypatch, fake_clock):
    token = token_of(make_link(pc_as_alex))
    assert join(phone, token, "Kit", monkeypatch).status_code == 201
    gone = (404, {"error": GONE})
    assert (lambda r: (r.status_code, r.json()))(phone.post("/api/join/check", json={"token": token})) == gone
    r = phone.post("/api/join/options", json={"token": token, "name": "Kit"})
    assert (r.status_code, r.json()) == gone
    second = token_of(make_link(pc_as_alex, "Pat"))
    cid = options(phone, second, "Pat")["challenge_id"]
    fake_clock.advance(timedelta(hours=24))
    for path, body in (("/api/join/check", {"token": second}),
                       ("/api/join", {"token": second, "challenge_id": cid, "credential": CRED, "name": "Pat"})):
        r = phone.post(path, json=body)
        assert (r.status_code, r.json()) == gone, path
    assert people(ddb) == 2


@pytest.mark.parametrize("where, status", [("http://localhost:8420", 409), ("http://127.0.0.1:8420", 409),
                                           ("https://evil.example", 421)])
def test_the_link_works_only_at_the_phone_address(where, status, app, pc_as_alex, ddb, monkeypatch):
    token = token_of(make_link(pc_as_alex))
    elsewhere = TestClient(app, base_url=where)
    for path, body in (("/api/join/check", {"token": token}), ("/api/join/options", {"token": token, "name": "Kit"}),
                       ("/api/join", {"token": token, "challenge_id": "x", "credential": CRED, "name": "Kit"})):
        r = elsewhere.post(path, json=body)
        assert r.status_code == status, path
        if status == 409:
            assert r.json() == {"error": NOT_HERE.format(address=TAILNET), "code": "not_here"}
    assert people(ddb) == 1
    phone = TestClient(app, base_url=TAILNET, headers=FORWARDED)
    assert join(phone, token, "Kit", monkeypatch).status_code == 201       # nothing was used up


def test_joining_needs_https_even_at_the_base_urls_host(books, monkeypatch):
    app = app_at(books, monkeypatch, "http://steward.home.example:8420")
    c = TestClient(app, base_url="http://steward.home.example:8420", headers=FORWARDED)
    r = c.post("/api/join/check", json={"token": "anything"})
    assert (r.status_code, r.json()["code"]) == (409, "not_here")


def test_a_challenge_for_one_link_cannot_join_with_another(phone, pc_as_alex, ddb, monkeypatch):
    kit = token_of(make_link(pc_as_alex, "Kit"))
    pat = token_of(make_link(pc_as_alex, "Pat"))
    cid = options(phone, kit, "Kit")["challenge_id"]
    r = join(phone, pat, "Pat", monkeypatch, challenge_id=cid)
    assert (r.status_code, r.json()) == (400, EXPIRED)
    assert people(ddb) == 1 and ddb.scalar(select(func.count()).select_from(Passkey)) == 0
    for token in (kit, pat):
        assert phone.post("/api/join/check", json={"token": token}).status_code == 200


def test_a_failed_passkey_leaves_the_link_usable(phone, pc_as_alex, ddb, alex, monkeypatch):
    token = token_of(make_link(pc_as_alex))
    cid = options(phone, token)["challenge_id"]

    def boom(rp, credential, challenge):
        raise pk.VerifyFailed("bad attestation")
    monkeypatch.setattr(pk, "verify_registration", boom)
    r = phone.post("/api/join", json={"token": token, "challenge_id": cid, "credential": CRED, "name": "Kit"})
    assert (r.status_code, r.json()) == (400, UNCHECKED)
    assert people(ddb) == 1 and phone.post("/api/join/check", json={"token": token}).status_code == 200
    # a passkey someone else already registered: refused, and the link still works
    ddb.add(Passkey(user_id=alex.id, credential_id=b"cred-taken", public_key=b"p", sign_count=0, label="A",
                    created_at=alex.created_at))
    ddb.commit()
    r = join(phone, token, "Kit", monkeypatch, cred_id=b"cred-taken")
    assert (r.status_code, r.json()) == (409, {"error": "This passkey is already registered."})
    assert people(ddb) == 1
    assert join(phone, token, "Kit", monkeypatch).status_code == 201


def test_a_bad_name_is_refused_before_the_passkey_is_made(phone, pc_as_alex, ddb, monkeypatch):
    token = token_of(make_link(pc_as_alex))
    r = phone.post("/api/join/options", json={"token": token, "name": "  "})
    assert (r.status_code, r.json()) == (422, {"error": "Enter a name, up to 80 characters."})
    cid = options(phone, token)["challenge_id"]
    r = join(phone, token, "x" * 81, monkeypatch, challenge_id=cid)
    assert r.status_code == 422 and people(ddb) == 1
    assert join(phone, token, "Kit", monkeypatch).status_code == 201


def test_the_token_never_reaches_a_log_or_another_answer(phone, pc_as_alex, ddb, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    made = pc_as_alex.post("/api/books/ours/join-links", json={"name": "Kit", "role": "viewer"})
    token = token_of(made.json())
    answers = [pc_as_alex.get("/api/books/ours/members"), pc_as_alex.get("/api/b/ours/welcome"),
               phone.post("/api/join/check", json={"token": token}),
               phone.post("/api/join/options", json={"token": token, "name": "  "}),
               phone.post("/api/join", json={"token": token, "challenge_id": "nope", "credential": CRED,
                                             "name": "Kit"})]

    def boom(rp, credential, challenge):
        raise pk.VerifyFailed(f"bad attestation for {credential}")
    cid = options(phone, token)["challenge_id"]
    monkeypatch.setattr(pk, "verify_registration", boom)
    answers.append(phone.post("/api/join", json={"token": token, "challenge_id": cid, "credential": CRED,
                                                 "name": "Kit"}))
    answers.append(join(phone, token, "Kit", monkeypatch))
    answers += [phone.post("/api/join/check", json={"token": token}), phone.get("/api/b/ours/welcome"),
                phone.get("/api/auth/me"), pc_as_alex.get("/api/books/ours/members"),
                pc_as_alex.delete(f"/api/books/ours/join-links/{made.json()['id']}")]
    assert answers[6].status_code == 201
    for r in answers:
        assert token not in r.text and token not in str(r.headers), r.request.url
    assert token not in caplog.text and CRED["id"] not in caplog.text
    ddb.rollback()
    assert token not in str([(r.token_hash, r.display_name) for r in ddb.scalars(select(JoinLink))])


def test_a_viewer_cannot_make_links_and_nobody_can_while_phone_access_is_off(app, pc, alex, ddb, ours, books,
                                                                             monkeypatch):
    kit = make_person(ddb, "kit", [(ours.id, "viewer")])
    at_pc(pc, "alex")
    link = make_link(pc, "Pat")
    at_pc(pc, "kit")
    for method, path, body in (("POST", "/api/books/ours/join-links", {"name": "Lee", "role": "viewer"}),
                               ("POST", f"/api/books/ours/members/{alex.id}/join-link", {"current_password": PW}),
                               ("DELETE", f"/api/books/ours/join-links/{link['id']}", None)):
        assert pc.request(method, path, json=body).status_code == 403, path
    off = TestClient(app_at(books, monkeypatch, "http://localhost:8420"), base_url="http://localhost:8420")
    at_pc(off, "alex")
    r = off.post("/api/books/ours/join-links", json={"name": "Lee", "role": "viewer"})
    assert (r.status_code, r.json()) == (409, {"error": PHONE_OFF, "code": "phone_off"})
    r = off.post(f"/api/books/ours/members/{kit.id}/join-link", json={"current_password": "not it"})
    assert (r.status_code, r.json()) == (409, {"error": PHONE_OFF, "code": "phone_off"})   # before the password
    ddb.rollback()
    assert ddb.scalar(select(func.count()).select_from(JoinLink)) == 1


def test_making_a_link_checks_the_name_and_the_role(pc_as_alex):
    r = pc_as_alex.post("/api/books/ours/join-links", json={"name": "", "role": "viewer"})
    assert (r.status_code, r.json()) == (422, {"error": "Enter a name, up to 80 characters."})
    r = pc_as_alex.post("/api/books/ours/join-links", json={"name": "Kit", "role": "owner"})
    assert (r.status_code, r.json()) == (422, {"error": "Choose manager or viewer."})


def test_a_cancelled_link_is_gone_and_a_new_one_undoes_it(phone, pc_as_alex, monkeypatch):
    link = make_link(pc_as_alex)
    assert pc_as_alex.delete(f"/api/books/ours/join-links/{link['id']}").status_code == 204
    assert phone.post("/api/join/check", json={"token": token_of(link)}).status_code == 404
    assert pc_as_alex.delete(f"/api/books/ours/join-links/{link['id']}").status_code == 404
    assert "join_id" not in str(pc_as_alex.get("/api/books/ours/members").json())
    again = make_link(pc_as_alex)                      # the undo: the same person, the same role, a new link
    assert [(m["display_name"], m["role"]) for m in pc_as_alex.get("/api/books/ours/members").json()["members"]
            if "join_id" in m] == [("Kit", "viewer")]
    assert join(phone, token_of(again), "Kit", monkeypatch).status_code == 201


def test_inviting_again_needs_the_managers_password_and_signs_the_person_out(phone, pc_as_alex, alex, ddb,
                                                                             monkeypatch):
    assert join(phone, token_of(make_link(pc_as_alex)), "Kit", monkeypatch).status_code == 201
    kit = user_named(ddb, "Kit")
    again = f"/api/books/ours/members/{kit.id}/join-link"
    r = pc_as_alex.post(again, json={"current_password": "not it"})
    assert (r.status_code, r.json()) == (403, {"error": "That isn't your current password."})
    r = pc_as_alex.post(again, json={})
    assert r.status_code == 403
    assert phone.get("/api/auth/me").status_code == 200 and passkeys_of(ddb, kit.id)
    r = pc_as_alex.post(f"/api/books/ours/members/{alex.id}/join-link", json={"current_password": PW})
    assert r.status_code == 403                                                    # not themself
    r = pc_as_alex.post(again, json={"current_password": PW})
    assert r.status_code == 201 and r.json()["again"] is True and r.json()["name"] == "Kit"
    assert phone.get("/api/auth/me").status_code == 401 and passkeys_of(ddb, kit.id) == []
    token = token_of(r.json())
    assert phone.post("/api/join/check", json={"token": token}).json() == {
        "book": "Ours", "inviter": "Alex", "name": "Kit", "again": True}
    opts = options(phone, token, "")                                               # the name isn't asked again
    assert opts["options"]["user"]["id"] == pk.user_handle(kit) and opts["options"]["excludeCredentials"] == []
    r = join(phone, token, "", monkeypatch, cred_id=b"cred-2", challenge_id=opts["challenge_id"])
    assert r.status_code == 201 and phone.get("/api/auth/me").json()["user"]["username"] == "kit"
    assert [p.credential_id for p in passkeys_of(ddb, kit.id)] == [b"cred-2"] and people(ddb) == 2


def test_book_members_shows_open_links_to_managers_only(pc, alex, ddb, ours):
    make_person(ddb, "kit", [(ours.id, "viewer")])
    at_pc(pc, "alex")
    link = make_link(pc, "Pat", "manager")
    members = pc.get("/api/books/ours/members").json()["members"]
    assert [(m.get("username"), m.get("can_invite_again")) for m in members if "user_id" in m and m["user_id"]] == [
        ("alex", False), ("kit", True)]
    joins = [m for m in members if "join_id" in m]
    assert joins == [{"status": "Invited", "join_id": str(link["id"]), "display_name": "Pat", "role": "manager",
                      "expires_at": link["expires_at"], "again": False}]
    at_pc(pc, "kit")
    members = pc.get("/api/books/ours/members").json()["members"]
    assert [m["username"] for m in members] == ["alex", "kit"]
    assert all("can_invite_again" not in m and "join_id" not in m for m in members)


def test_the_new_member_lands_in_the_partner_welcome(phone, pc_as_alex, monkeypatch):
    assert join(phone, token_of(make_link(pc_as_alex)), "Kit", monkeypatch).status_code == 201
    w = phone.get("/api/b/ours/welcome").json()
    assert (w["kind"], w["inviter"]) == ("partner", "Alex")


def test_a_passkey_only_member_has_no_password_to_sign_in_with_or_change(phone, pc_as_alex, monkeypatch):
    assert join(phone, token_of(make_link(pc_as_alex)), "Kit", monkeypatch).status_code == 201
    r = phone.post("/api/auth/password", json={"current_password": "anything", "new_password": "a-new-one-now"})
    assert (r.status_code, r.json()) == (409, {"error": PASSKEY_ONLY})
    for username, password in (("kit", "anything"), ("kit", ""), ("alex", "not it")):
        r = TestClient(phone.app, base_url=TAILNET, headers=FORWARDED).post(
            "/api/auth/login", json={"username": username, "password": password})
        assert (r.status_code, r.json()) == (401, {"error": WRONG}), username


def test_join_tries_are_limited(phone):
    for _ in range(10):
        assert phone.post("/api/join/check", json={"token": "not-a-link"}).status_code == 404
    assert phone.post("/api/join/check", json={"token": "not-a-link"}).status_code == 429
    assert phone.post("/api/join/options", json={"token": "not-a-link", "name": "Kit"}).status_code == 429
    assert phone.post("/api/join", json={"token": "x", "challenge_id": "x", "credential": CRED}).status_code == 429


def test_the_welcome_says_the_phone_address_only_on_https(pc_as_alex, books, monkeypatch):
    assert pc_as_alex.get("/api/b/ours/welcome").json()["phone"] == {"address": TAILNET}
    off = TestClient(app_at(books, monkeypatch, "http://localhost:8420"), base_url="http://localhost:8420")
    at_pc(off, "alex")
    assert off.get("/api/b/ours/welcome").json()["phone"] == {"address": None}


def test_me_says_whether_the_person_has_a_password(pc_as_alex):
    assert pc_as_alex.get("/api/auth/me").json()["user"]["password"] is True


def test_a_passkey_only_member_reset_by_a_manager_has_a_password_they_can_change(phone, pc_as_alex, ddb, monkeypatch):
    """A reset gives a passkey-only member a password the manager chose: from then on they have one, so /me says so and
    they can change it to one only they know."""
    assert join(phone, token_of(make_link(pc_as_alex)), "Kit", monkeypatch).status_code == 201
    kit = user_named(ddb, "Kit")
    assert kit.password_set is False
    r = pc_as_alex.post(f"/api/users/{kit.id}/reset-password", json={"current_password": PW, "password": "set-by-alex-1"})
    assert r.status_code == 204, r.text
    assert user_named(ddb, "Kit").password_set is True
    kit_phone = TestClient(phone.app, base_url=TAILNET, headers=FORWARDED)
    login(kit_phone, "kit", "set-by-alex-1")
    assert kit_phone.get("/api/auth/me").json()["user"]["password"] is True
    r = kit_phone.post("/api/auth/password", json={"current_password": "set-by-alex-1", "new_password": "only-kit-knows-2"})
    assert r.status_code == 204, r.text
    login(TestClient(phone.app, base_url=TAILNET, headers=FORWARDED), "kit", "only-kit-knows-2")


def test_every_password_set_counts_as_having_one(ddb, ours):
    """The CLI's reset-password, the setup window's Reset password and an emailed reset all go through set_password."""
    kit = make_person(ddb, "kit", [(ours.id, "viewer")])
    kit.password_set = False
    ddb.commit()
    users.set_password(ddb, kit, "a-fresh-one-3")
    assert user_named(ddb, kit.display_name).password_set is True
