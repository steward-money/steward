"""join_link and user.password_set (simple install project 5): a one-time invite link, kept only as its token's
SHA-256, adds someone to a book with a passkey and no password. Every account before this had a password, so the new
column starts true for all of them. "user" changes in a batch rebuild, as d0009's; env.py turns foreign keys off for
it and checks every link afterwards.

Revision ID: d0010
Revises: d0009
"""
import sqlalchemy as sa
from alembic import op

revision = "d0010"
down_revision = "d0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("user") as batch:
        batch.add_column(sa.Column("password_set", sa.Boolean(), nullable=False, server_default=sa.true()))
    op.create_table(
        "join_link",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("book_id", sa.Integer(), nullable=False),
        sa.Column("role", sa.String(length=8), nullable=False),
        sa.Column("display_name", sa.String(length=80), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("again", sa.Boolean(), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("created_by", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("used_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint("role IN ('manager', 'viewer')", name="ck_join_link_role"),
        sa.ForeignKeyConstraint(["book_id"], ["book.id"]),
        sa.ForeignKeyConstraint(["created_by"], ["user.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_hash"),
    )
    op.create_index("ix_join_link_book_id", "join_link", ["book_id"])


def downgrade() -> None:
    op.drop_index("ix_join_link_book_id", table_name="join_link")
    op.drop_table("join_link")
    with op.batch_alter_table("user") as batch:
        batch.drop_column("password_set")
