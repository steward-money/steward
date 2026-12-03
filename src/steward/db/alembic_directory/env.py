from alembic import context

from steward.db.directory_models import DirectoryBase
from steward.db.migrate import MigrationFailed

target_metadata = DirectoryBase.metadata


def run_migrations_online() -> None:
    engine = context.config.attributes["engine"]  # the directory is only ever migrated by steward.db.migrate
    with engine.connect() as connection:
        # As the book env (steward/db/alembic/env.py): a batch rebuild of "user" drops a table every sign-in table
        # points at, so enforcement is off for the run. The pragma only changes outside a transaction, so it goes
        # straight to the driver before Alembic begins one.
        raw = connection.connection.driver_connection
        raw.execute("PRAGMA foreign_keys = OFF")
        try:
            context.configure(connection=connection, target_metadata=target_metadata, render_as_batch=True)
            with context.begin_transaction():
                context.run_migrations()
        finally:
            # What can still be open is the read of alembic_version Alembic autobegan; the pragmas are ignored
            # inside a transaction, so end it first.
            if connection.in_transaction():
                connection.rollback()
            try:
                broken = raw.execute("PRAGMA foreign_key_check").fetchall()   # what enforcement would have refused
            finally:
                raw.execute("PRAGMA foreign_keys = ON")
        if broken:
            tables = sorted({row[0] for row in broken})
            raise MigrationFailed(f"The directory has {len(broken)} broken links, in {', '.join(tables)}.")


run_migrations_online()
