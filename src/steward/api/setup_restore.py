"""Restore on a new computer, in Steward's first run (simple install 3c; claim S26). The spare key is taken before
anyone has signed in, so every route answers only on the computer Steward runs on (api/local.py, checked first, before
anything is read), and the two that read a body only with a working one-time setup link while no account exists. They
are limited per address on a door of their own (behind Docker the browsers on this computer share one count), so
wrong keys don't use up the account form's tries.

The key is in the body of one POST and nowhere else: no address, no header, no answer and no log line (the request log
writes the route's template only, steward/logs.py). A good key is written as a pending key and Steward stops itself;
the next start finishes the restore (services/new_pc_restore.py)."""
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from steward.api.body import json_object
from steward.api.local import on_this_machine
from steward.auth import setup_link
from steward.auth.ratelimit import SETUP, limit
from steward.deps import directory_db, now
from steward.services import new_pc_restore

NOT_HERE = "Restore on the computer Steward runs on, at http://localhost:8420."


def here_only(request: Request) -> None:
    if not on_this_machine(request):
        raise HTTPException(403, detail={"error": NOT_HERE})


router = APIRouter(prefix="/api/setup/restore", dependencies=[Depends(here_only)])
LIMITED = [Depends(limit("setup-restore", SETUP))]
NO_STORE = {"Cache-Control": "no-store"}


def _link(db: Session, body: dict) -> None:
    try:
        setup_link.check(db, body.get("token"), now())
    except setup_link.AlreadySetUp:
        raise HTTPException(409, detail={"error": setup_link.ALREADY}) from None
    except setup_link.LinkGone:
        raise HTTPException(400, detail={"error": setup_link.LINK_GONE}) from None


@router.post("/look", dependencies=LIMITED)
def look(request: Request, body: dict = Depends(json_object), db: Session = Depends(directory_db)):
    _link(db, body)
    s = request.app.state.settings
    folder = s.restore_from_shown or (str(s.restore_from) if s.restore_from is not None else None)
    return JSONResponse({"folder": folder, "runs": new_pc_restore.runs(s)}, headers=NO_STORE)


@router.post("", dependencies=LIMITED)
def start(request: Request, background: BackgroundTasks, body: dict = Depends(json_object),
          db: Session = Depends(directory_db)):
    _link(db, body)
    text = body.pop("key", None)
    try:
        stamp = new_pc_restore.arm(request.app.state.settings, text, body.get("stamp"), now())
    except new_pc_restore.Refused as e:
        raise HTTPException(422, detail={"error": new_pc_restore.WORDS[e.code], "code": e.code}) from None
    finally:
        text = None
    background.add_task(request.app.state.restart)
    return JSONResponse({"restoring": True, "stamp": stamp}, status_code=202, headers=NO_STORE,
                        background=background)


@router.get("")
def state(request: Request):
    return JSONResponse(new_pc_restore.status(request.app.state.settings), headers=NO_STORE)
