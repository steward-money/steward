"""Simple install spec 8.3 and claim S18: Your spare key. The key is shown only on the computer Steward runs on
(api/local.py), only to a manager of the household book (install_manager), and only after their password and a confirm,
each time. The checks run in that order, so a request from anywhere else is refused before anyone's password is read
and counts no try.

The key is in the body of a successful POST and nowhere else: no address, no log line (the request log writes the
route's template only, steward/logs.py), and Cache-Control: no-store keeps it out of the browser's cache. The record
says when it was shown, never the key (auth/spare_key.py)."""
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from steward.api.auth import require_current_password
from steward.api.body import bad, json_object
from steward.api.local import on_this_machine
from steward.auth import spare_key
from steward.auth.ratelimit import SPARE_KEY, limit
from steward.db.directory_models import User
from steward.deps import directory_db, install_manager, now, today

router = APIRouter(prefix="/api/spare-key")

NOT_HERE = "Save your spare key on the computer Steward runs on, at http://localhost:8420."
CONFIRM = "Confirm to show your spare key."
NEEDS_PASSWORD = "Enter your password."


def here_only(request: Request) -> None:
    if not on_this_machine(request):
        raise HTTPException(403, detail={"error": NOT_HERE})


@router.get("")
def status(request: Request, me: User = Depends(install_manager), ddb: Session = Depends(directory_db)):
    here = on_this_machine(request)
    at = spare_key.shown_at(ddb)
    return {"can_save": here, "here": here, "shown_at": at.isoformat() if at else None}


@router.post("", dependencies=[Depends(here_only)])
def show(request: Request, me: User = Depends(install_manager),
         _limit: None = Depends(limit("spare-key", SPARE_KEY)), body: dict = Depends(json_object),
         ddb: Session = Depends(directory_db)):
    if body.get("confirm") is not True:
        raise bad(CONFIRM)
    password = body.get("password")
    if not isinstance(password, str) or not password:
        raise bad(NEEDS_PASSWORD, 403, field="password")
    t = now()
    user = ddb.get(User, me.id)          # install_manager let its copy go; the password check counts on this one
    try:
        require_current_password(request, ddb, user, password, t)
    except HTTPException as e:
        if e.status_code == 403:
            raise bad(e.detail["error"], 403, field="password") from None
        raise
    spare_key.record_shown(ddb, t)
    key = request.app.state.books.master
    return JSONResponse({"groups": spare_key.groups(key), "file_name": spare_key.FILE_NAME,
                         "file_text": spare_key.file_text(key, today()), "shown_at": t.isoformat()},
                        headers={"Cache-Control": "no-store"})
