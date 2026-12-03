"""The household of an install the setup window made, for the card on Home (install-health.spec.ts) and the Get Steward
ready rows (ready.spec.ts). Runs after seed_empty.py, with STEWARD_SETUP_WINDOW=1 as the server has it: alex has seen the
welcome and confirmed a profile (so Home is the first screen), and vera is a viewer in the household book, who looks after nothing. No backup
folder is set and the spare key was never shown. server.sh then stores a notice from the window with `steward
window-notice save`, the command the window itself uses."""
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from steward import deps
from steward.auth.users import create_user
from steward.books.registry import open_books
from steward.books.service import add_membership
from steward.db.directory_models import User
from steward.services.profile import mark
from steward.settings import Settings

settings = Settings()
assert settings.setup_window and settings.backup_dir is None, "the server's settings are an install the window made"
books = open_books(settings)
ours = books.book("ours")
with Session(books.directory) as ddb:
    vera = create_user(ddb, "vera", "vera@example.com", "Vera", "pw-viewer-window-2026")
    add_membership(ddb, vera.id, ours.id, "viewer", by=None, note="e2e", welcomed=True)
    ddb.execute(text("UPDATE membership SET welcome_seen_at = created_at WHERE welcome_seen_at IS NULL"))
    ddb.commit()
    ids = list(ddb.scalars(select(User.id).where(User.username.in_(["alex", "vera"]))))
# Home, not the profile that opens in its place until a person has confirmed theirs, is what alex and vera land on.
with Session(books.engine_for(ours)) as db:
    for user_id in ids:
        mark(db, user_id, deps.now(), confirmed=True)
    db.commit()
books.dispose()
print("install-health household seeded")
