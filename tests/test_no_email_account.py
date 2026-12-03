"""An account with no email address works everywhere, and each person can add or change theirs
(simple install project 4a, task 2)."""
import pytest
from sqlalchemy import select

from steward.api.auth import EMAIL_TAKEN
from steward.api.install import NO_ADDRESS
from steward.auth.users import create_user
from steward.books.service import add_membership
from steward.db.directory_models import User
from steward.watch.outbox import addresses, deliver
from tests.factories import login, make_person
from tests.test_app_settings import EMAIL

PARENT = "margaret-ellis"
PW = "pw-one-two-3"


@pytest.fixture
def no_email_user(ddb, ours):
    u = create_user(ddb, "alex", None, "Alex", PW)
    add_membership(ddb, u.id, ours.id, "manager", by=None)
    ddb.commit()
    return u


@pytest.fixture
def robin(ddb, ours):
    return make_person(ddb, "robin", [(ours.id, "viewer")])


@pytest.fixture
def manager_client_no_email(client, ddb, ours, margaret, app):
    """jr manages ours and the parent book, with no address on file; email settings are saved so the mailer is ready."""
    jr = ddb.scalar(select(User).where(User.username == "jr"))
    jr.email = None
    ddb.commit()
    login(client, "jr")
    assert client.put("/api/install/settings/email", json=EMAIL).status_code == 200
    return client


def test_forgot_sends_nothing_for_an_account_with_no_email_and_answers_the_same(client, no_email_user, app):
    r = client.post("/api/auth/forgot", json={"username": "alex"})
    assert r.status_code == 202 and r.json() == client.post("/api/auth/forgot", json={"username": "nobody"}).json()
    assert app.state.mailer.sent == []


def test_alerts_skip_a_person_with_no_email_without_failing_the_others(books, ddb, no_email_user, robin):
    wanted = [no_email_user.id, robin.id]
    emails = addresses(books.directory, wanted)
    assert emails == {robin.id: "robin@x.com"}
    sent = []

    class Mailer:
        def send(self, to, subject, text, html=None):
            sent.append(to)

    ok, failed, error = deliver(Mailer(), wanted, [], "Subject", "Text", None, emails)
    assert (ok, failed, error, sent) == ([robin.id], [], None, ["robin@x.com"])


def test_the_watch_lists_leave_out_a_person_with_no_email(books, margaret, ddb, mdb):
    from steward.watch.recipients import members, summary_to, urgent_to
    alex = create_user(ddb, "alex", None, "Alex", PW)
    add_membership(ddb, alex.id, margaret.id, "manager", by=None)
    ddb.commit()
    people = members(books.directory, margaret.id)
    assert any(m.email is None for m in people)
    assert all(m.email is not None for m in urgent_to(mdb, people) + summary_to(mdb, people))
    assert {m.name for m in urgent_to(mdb, people)} == {"Jr"}


def test_the_test_emails_ask_for_an_address_first(manager_client_no_email):
    for path in ("/api/install/email/test", f"/api/b/{PARENT}/watching/test-email"):
        r = manager_client_no_email.post(path, json={})
        assert r.status_code == 409 and r.json() == {"error": NO_ADDRESS, "field": "email"}


def test_the_watching_rows_say_who_has_no_email(manager_client_no_email):
    people = manager_client_no_email.get(f"/api/b/{PARENT}/watching").json()["people"]
    assert {p["name"]: p["has_email"] for p in people} == {"Jr": False, "Vee": True}


def test_changing_ones_email_needs_the_current_password(signed_in):
    assert signed_in.patch("/api/auth/me", json={"email": "alex@example.com"}).status_code == 403
    assert signed_in.patch("/api/auth/me", json={"email": "alex@example.com", "current_password": "nope-nope-1"}
                           ).status_code == 403
    assert signed_in.get("/api/auth/me").json()["user"]["email"] == "jr@x.com"
    r = signed_in.patch("/api/auth/me", json={"email": "Alex@Example.com", "current_password": PW})
    assert r.status_code == 200 and signed_in.get("/api/auth/me").json()["user"]["email"] == "alex@example.com"
    assert signed_in.patch("/api/auth/me", json={"email": None, "current_password": PW}).json()["user"]["email"] is None
    assert signed_in.patch("/api/auth/me", json={"email": "alex@example.com", "current_password": PW}).status_code == 200
    assert signed_in.patch("/api/auth/me", json={"email": "", "current_password": PW}).json()["user"]["email"] is None


def test_a_bad_address_is_refused_on_its_field(signed_in):
    r = signed_in.patch("/api/auth/me", json={"email": "not an address", "current_password": PW})
    assert r.status_code == 422 and r.json()["error"] and r.json()["field"] == "email"


def test_a_taken_address_is_refused_on_its_field(signed_in, robin):
    r = signed_in.patch("/api/auth/me", json={"email": "Robin@x.com", "current_password": PW})
    assert (r.status_code, r.json()) == (409, {"error": EMAIL_TAKEN, "field": "email"})
    assert signed_in.patch("/api/auth/me", json={"email": "jr@x.com", "current_password": PW}).status_code == 200   # one's own


def test_a_name_change_still_needs_no_password(signed_in):
    r = signed_in.patch("/api/auth/me", json={"display_name": "Al"})
    assert r.status_code == 200 and r.json()["user"]["display_name"] == "Al"


def test_an_account_with_no_email_is_reset_from_the_terminal_and_signs_in(settings, client, no_email_user, books):
    from typer.testing import CliRunner
    from steward.cli import app as cli
    r = CliRunner().invoke(cli, ["reset-password", "alex", "--password", "brand-new-pass-1"])
    assert r.exit_code == 0, r.output
    assert client.post("/api/auth/login", json={"username": "alex", "password": "brand-new-pass-1"}).status_code == 200
    assert client.get("/api/auth/me").json()["user"]["email"] is None
