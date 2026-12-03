"""user.email is optional (simple install project 4a): NULL is an account with no address, an empty one is refused, and
real addresses stay unique (SQLite's UNIQUE lets many rows hold NULL). An empty address left by 0.1.x becomes NULL
between the two batch rebuilds of "user"; env.py turns foreign keys off for them and checks every link afterwards. Going back refuses while any account has no address.

Revision ID: d0009
Revises: d0008
"""
import sqlalchemy as sa
from alembic import op

revision = "d0009"
down_revision = "d0008"
branch_labels = None
depends_on = None

NOT_EMPTY = "ck_user_email_not_empty"


def upgrade() -> None:
    with op.batch_alter_table("user") as batch:
        batch.alter_column("email", existing_type=sa.String(length=200), nullable=True)
    # 0.1.x stored '' (or spaces) for an account made with no address; it becomes no address before the check refuses ''.
    op.execute(sa.text("UPDATE \"user\" SET email = NULL WHERE trim(email) = ''"))
    with op.batch_alter_table("user") as batch:
        batch.create_check_constraint(NOT_EMPTY, "email IS NULL OR email <> ''")


def downgrade() -> None:
    from steward.db.migrate import MigrationFailed
    missing = op.get_bind().execute(sa.text('SELECT count(*) FROM "user" WHERE email IS NULL')).scalar()
    if missing:
        accounts = "1 account has" if missing == 1 else f"{missing} accounts have"
        raise MigrationFailed(f"{accounts} no email address. Add one to each before going back past d0009.")
    with op.batch_alter_table("user") as batch:
        batch.drop_constraint(NOT_EMPTY, type_="check")
        batch.alter_column("email", existing_type=sa.String(length=200), nullable=False)
