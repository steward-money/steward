"""Simple install project 4a, Task 1: an account's email is optional. The directory keeps None for no address, refuses
an empty one, and keeps real addresses unique. d0009 makes the change in a batch rebuild of "user" and keeps every row
and every link to it; going back refuses while any account has no address. Setup accepts an empty email and names the
field it refuses."""
import pytest
from alembic import command
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from steward import clock
from steward.auth import setup_link
from steward.auth.users import EMAIL_RULE, BadEmail, UserExists, clean_email, create_user
from steward.db.engine import make_engine
from steward.db.keys import directory_key, ensure_key
from steward.db.migrate import MigrationFailed, _directory_config, run_directory_migrations

STAMP = "2026-11-22 00:00:00.000000"
LATER = "2999-01-01 00:00:00.000000"


@pytest.fixture
def directory(ddb):
    return ddb


@pytest.fixture
def setup_token(ddb, ours):
    return setup_link.issue(ddb, clock.now())


def make_directory_at(tmp_path, revision, people):
    """A directory migrated to `revision` holding Ours and these (username, email) people, each with a passkey, a
    session and a membership."""
    eng = make_engine(tmp_path / "directory.db", directory_key(ensure_key(tmp_path / "steward_key")))
    command.upgrade(_directory_config(eng), revision)
    with eng.begin() as c:
        c.execute(text("INSERT INTO book (id, slug, name, kind, owner_names, file, key_scheme, created_at) "
                       "VALUES (1, 'ours', 'Ours', 'household', '[]', 'steward.db', 'raw', :t)"), {"t": STAMP})
        for i, (username, email) in enumerate(people, start=1):
            c.execute(text("INSERT INTO user (id, username, email, display_name, password_hash, created_at, "
                           "failed_logins, is_placeholder) VALUES (:i, :u, :e, :u, 'h', :t, 0, 0)"),
                      {"i": i, "u": username, "e": email, "t": STAMP})
            c.execute(text("INSERT INTO passkey (user_id, credential_id, public_key, sign_count, label, created_at) "
                           "VALUES (:i, :cred, :pk, 0, 'Phone', :t)"),
                      {"i": i, "cred": f"cred-{i}".encode(), "pk": f"pk-{i}".encode(), "t": STAMP})
            c.execute(text("INSERT INTO session (user_id, token_hash, device_label, created_at, last_seen_at, "
                           "expires_at) VALUES (:i, :h, 'Laptop', :t, :t, :f)"),
                      {"i": i, "h": f"session-{i}", "t": STAMP, "f": LATER})
            c.execute(text("INSERT INTO membership (user_id, book_id, role, created_at) "
                           "VALUES (:i, 1, 'manager', :t)"), {"i": i, "t": STAMP})
    return eng


def rows(engine, *tables):
    with engine.connect() as c:
        return {t: [dict(r._mapping) for r in c.execute(text(f'SELECT * FROM "{t}" ORDER BY rowid'))] for t in tables}


def revision_of(engine):
    with engine.connect() as c:
        return c.execute(text("SELECT version_num FROM alembic_version")).scalar()


def email_nullable(engine):
    return next(col for col in inspect(engine).get_columns("user") if col["name"] == "email")["nullable"]


@pytest.fixture
def dir_engines():
    made = []
    yield made
    for eng in made:
        eng.dispose()


def test_two_people_can_have_no_email_and_a_real_email_stays_unique(directory):
    create_user(directory, "alex", None, "Alex", "pw-one-two-3")
    create_user(directory, "kit", None, "Kit", "pw-four-five-6")
    create_user(directory, "robin", "robin@example.com", "Robin", "pw-seven-eight-9")
    with pytest.raises(UserExists):
        create_user(directory, "rob2", "Robin@Example.com ", "Rob", "pw-ten-eleven-12")


def test_an_empty_email_at_create_user_is_no_email(directory):
    assert create_user(directory, "alex", "  ", "Alex", "pw-one-two-3").email is None


def test_an_empty_email_is_refused_by_the_table(directory):
    with pytest.raises(IntegrityError, match="ck_user_email_not_empty"):    # SQLite checks at the statement
        directory.execute(text("INSERT INTO user (username, email, display_name, password_hash, created_at, "
                               "failed_logins, is_placeholder) VALUES ('x', '', 'X', 'h', '2026-11-22', 0, 0)"))
        directory.commit()


def test_a_real_email_is_unique_in_the_table(directory):
    insert = text("INSERT INTO user (username, email, display_name, password_hash, created_at, failed_logins, "
                  "is_placeholder) VALUES (:u, :e, 'X', 'h', '2026-11-22', 0, 0)")
    directory.execute(insert, {"u": "a", "e": None})
    directory.execute(insert, {"u": "b", "e": None})
    directory.execute(insert, {"u": "c", "e": "c@example.com"})
    directory.commit()
    with pytest.raises(IntegrityError, match="UNIQUE constraint failed: user.email"):
        directory.execute(insert, {"u": "d", "e": "c@example.com"})
        directory.commit()


@pytest.mark.parametrize("raw,clean", [
    (None, None), ("", None), ("   ", None), (" Alex@Example.COM ", "alex@example.com"),
])
def test_clean_email_reads_nothing_as_none_and_lowercases_an_address(raw, clean):
    assert clean_email(raw) == clean


@pytest.mark.parametrize("raw", ["nope", "a@b", "a b@c.com", "x" * 195 + "@b.com", 5, ["a@b.com"]])
def test_clean_email_refuses_what_is_not_an_address(raw):
    with pytest.raises(BadEmail, match=EMAIL_RULE.replace(".", r"\.")):
        clean_email(raw)


def test_the_migration_keeps_every_row_and_every_link(tmp_path, dir_engines):
    engine = make_directory_at(tmp_path, "d0008", people=[("alex", "alex@example.com"), ("kit", "kit@example.com")])
    dir_engines.append(engine)
    before = rows(engine, "user", "passkey", "session", "membership")
    command.upgrade(_directory_config(engine), "d0009")
    assert revision_of(engine) == "d0009" and email_nullable(engine) is True
    assert rows(engine, "user", "passkey", "session", "membership") == before
    with engine.connect() as c:
        assert c.exec_driver_sql("PRAGMA foreign_key_check").fetchall() == []
        assert c.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
    insert = text("INSERT INTO user (username, email, display_name, password_hash, created_at, failed_logins, "
                  "is_placeholder) VALUES ('kit2', :e, 'K', 'h', :t, 0, 0)")
    for email, refusal in (("kit@example.com", "UNIQUE constraint failed: user.email"), ("", "ck_user_email_not_empty")):
        with engine.begin() as c, pytest.raises(IntegrityError, match=refusal):   # the rebuilt table keeps both rules
            c.execute(insert, {"e": email, "t": STAMP})


def test_the_migration_reads_an_empty_email_as_no_email_and_keeps_every_link(tmp_path, dir_engines):
    # 0.1.x stored '' for `steward create-user NAME ""` (create_user only stripped it); d0009's check refuses ''.
    people = [("alex", ""), ("kit", "kit@example.com"), ("sam", "   ")]
    engine = make_directory_at(tmp_path, "d0008", people=people)
    dir_engines.append(engine)
    before = rows(engine, "user", "passkey", "session", "membership")
    command.upgrade(_directory_config(engine), "d0009")
    assert revision_of(engine) == "d0009" and email_nullable(engine) is True
    after = rows(engine, "user", "passkey", "session", "membership")
    assert [u["email"] for u in after["user"]] == [None, "kit@example.com", None]
    assert [{**u, "email": None} for u in after["user"]] == [{**u, "email": None} for u in before["user"]]
    assert {t: after[t] for t in ("passkey", "session", "membership")} == {
        t: before[t] for t in ("passkey", "session", "membership")}
    with engine.connect() as c:
        assert c.exec_driver_sql("PRAGMA foreign_key_check").fetchall() == []
        assert c.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
    with engine.begin() as c, pytest.raises(IntegrityError, match="ck_user_email_not_empty"):
        c.execute(text("INSERT INTO user (username, email, display_name, password_hash, created_at, failed_logins, "
                       "is_placeholder) VALUES ('x', '', 'X', 'h', :t, 0, 0)"), {"t": STAMP})


def test_downgrade_refuses_while_an_account_has_no_email(tmp_path, dir_engines):
    engine = make_directory_at(tmp_path, "d0009", people=[("alex", None), ("kit", "kit@example.com"), ("sam", None)])
    dir_engines.append(engine)
    before = rows(engine, "user", "passkey", "session", "membership")
    with pytest.raises(MigrationFailed, match="2 accounts have no email address"):
        command.downgrade(_directory_config(engine), "d0008")
    assert revision_of(engine) == "d0009" and email_nullable(engine) is True
    assert rows(engine, "user", "passkey", "session", "membership") == before
    with engine.connect() as c:
        assert c.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1


def test_downgrade_with_every_address_present_restores_not_null(tmp_path, dir_engines):
    engine = make_directory_at(tmp_path, "d0009", people=[("alex", "alex@example.com"), ("kit", "kit@example.com")])
    dir_engines.append(engine)
    before = rows(engine, "user", "passkey", "session", "membership")
    command.downgrade(_directory_config(engine), "d0008")
    assert revision_of(engine) == "d0008" and email_nullable(engine) is False
    assert rows(engine, "user", "passkey", "session", "membership") == before
    with engine.connect() as c:
        assert c.exec_driver_sql("PRAGMA foreign_key_check").fetchall() == []


def test_a_broken_link_stops_the_migration_run(tmp_path, dir_engines):
    engine = make_directory_at(tmp_path, "head", people=[("alex", "alex@example.com")])
    dir_engines.append(engine)
    raw = engine.raw_connection()
    try:
        raw.driver_connection.execute("PRAGMA foreign_keys = OFF")
        raw.driver_connection.execute("INSERT INTO session (user_id, token_hash, device_label, created_at, "
                                      f"last_seen_at, expires_at) VALUES (99, 'orphan', 'X', '{STAMP}', '{STAMP}', "
                                      f"'{LATER}')")
        raw.driver_connection.execute("PRAGMA foreign_keys = ON")
    finally:
        raw.close()
    with pytest.raises(MigrationFailed, match="session"):
        run_directory_migrations(engine)
    with engine.connect() as c:
        assert c.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1


def test_setup_makes_an_account_with_no_email_and_it_signs_in_by_username(client, setup_token):
    r = client.post("/api/setup", json={"token": setup_token, "display_name": "Alex", "username": "alex", "email": "",
                                        "password": "pw-one-two-3"})
    assert r.status_code == 200
    client.post("/api/auth/logout")
    assert client.post("/api/auth/login", json={"username": "alex", "password": "pw-one-two-3"}).status_code == 200
    assert client.get("/api/auth/me").json()["user"]["email"] is None


def test_setup_with_no_email_field_at_all_is_no_email(client, setup_token):
    r = client.post("/api/setup", json={"token": setup_token, "display_name": "Alex", "username": "alex",
                                        "password": "pw-one-two-3"})
    assert r.status_code == 200 and client.get("/api/auth/me").json()["user"]["email"] is None


@pytest.mark.parametrize("email", ["nope", "a@b", "x" * 195 + "@b.com", 7])
def test_setup_refuses_a_malformed_email_on_its_field(client, setup_token, email):
    r = client.post("/api/setup", json={"token": setup_token, "display_name": "A", "username": "alex", "email": email,
                                        "password": "pw-one-two-3"})
    assert r.status_code == 422 and r.json() == {"error": EMAIL_RULE, "field": "email"}


def password_set_column(engine):
    return next((col for col in inspect(engine).get_columns("user") if col["name"] == "password_set"), None)


def test_d0010_adds_join_link_and_marks_every_account_as_having_a_password(tmp_path, dir_engines):
    # Simple install project 5, Task 3: an invite link makes an account with no password; everyone before had one.
    engine = make_directory_at(tmp_path, "d0009", people=[("alex", "alex@example.com"), ("kit", None)])
    dir_engines.append(engine)
    before = rows(engine, "user", "passkey", "session", "membership")
    run_directory_migrations(engine)
    assert revision_of(engine) == "d0010" and "join_link" in inspect(engine).get_table_names()
    assert password_set_column(engine)["nullable"] is False
    after = rows(engine, "user", "passkey", "session", "membership")
    assert [u.pop("password_set") for u in after["user"]] == [1, 1]
    assert after == before
    with engine.begin() as c:   # a new account takes the default too
        c.execute(text("INSERT INTO user (username, email, display_name, password_hash, created_at, failed_logins, "
                       "is_placeholder) VALUES ('sam', NULL, 'Sam', 'h', :t, 0, 0)"), {"t": STAMP})
        assert c.execute(text("SELECT password_set FROM user WHERE username = 'sam'")).scalar() == 1
    insert = text("INSERT INTO join_link (book_id, role, display_name, user_id, again, token_hash, created_by, "
                  "created_at, expires_at) VALUES (1, :role, 'Robin', 99, 0, :h, 1, :t, :t)")
    with engine.begin() as c, pytest.raises(IntegrityError, match="ck_join_link_role"):
        c.execute(insert, {"role": "owner", "h": "a" * 64, "t": STAMP})
    with engine.begin() as c:
        c.execute(insert, {"role": "viewer", "h": "b" * 64, "t": STAMP})
    with engine.begin() as c, pytest.raises(IntegrityError, match="UNIQUE constraint failed: join_link.token_hash"):
        c.execute(insert, {"role": "viewer", "h": "b" * 64, "t": STAMP})
    with engine.connect() as c:
        assert c.exec_driver_sql("PRAGMA foreign_key_check").fetchall() == []
        assert c.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1


def test_d0010_downgrade_drops_join_link_and_password_set_and_keeps_every_link(tmp_path, dir_engines):
    engine = make_directory_at(tmp_path, "d0010", people=[("alex", "alex@example.com"), ("kit", "kit@example.com")])
    dir_engines.append(engine)
    before = rows(engine, "user", "passkey", "session", "membership")
    command.downgrade(_directory_config(engine), "d0009")
    assert revision_of(engine) == "d0009" and "join_link" not in inspect(engine).get_table_names()
    assert password_set_column(engine) is None
    assert rows(engine, "user", "passkey", "session", "membership") == {
        **before, "user": [{k: v for k, v in u.items() if k != "password_set"} for u in before["user"]]}
    with engine.connect() as c:
        assert c.exec_driver_sql("PRAGMA foreign_key_check").fetchall() == []
        assert c.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
