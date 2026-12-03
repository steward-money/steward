"""The card on Home for whoever looks after Steward: GET says what needs them, PUT puts one line off or brings it back.
Managers of the household book only (install_manager). Nothing here reaches the network (services/install_health.py)."""
from dataclasses import asdict
from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

import steward
from steward.api.body import NOT_UNDERSTOOD, bad, json_object
from steward.api.local import on_this_machine
from steward.auth import spare_key
from steward.db.directory_models import User
from steward.deps import directory_db, install_manager, now, today
from steward.services import install_health as ih
from steward.services import window_notice

router = APIRouter(prefix="/api/install-health")


def _answer(request: Request, ddb: Session) -> dict:
    settings = request.app.state.settings
    got = ih.lines(managed=settings.setup_window, version=steward.__version__,
                   released=date.fromisoformat(steward.RELEASED[1]), today=today(), notice=window_notice.read(ddb, now()),
                   spare_shown=spare_key.shown_at(ddb) is not None, backup_dir_set=settings.backup_dir is not None,
                   backups_shown=settings.backups_dir_label, later=ih.load_later(ddb))
    return {"managed": settings.setup_window, "here": on_this_machine(request), "lines": [asdict(line) for line in got]}


@router.get("")
def read(request: Request, me: User = Depends(install_manager), ddb: Session = Depends(directory_db)):
    return _answer(request, ddb)


@router.put("/later")
def later(request: Request, me: User = Depends(install_manager), body: dict = Depends(json_object),
          ddb: Session = Depends(directory_db)):
    key, wait = body.get("key"), body.get("later")
    if set(body) != {"key", "later"} or not isinstance(wait, bool) or not isinstance(key, str):
        raise bad(NOT_UNDERSTOOD)
    if key not in ih.CAN_WAIT:
        raise HTTPException(422, detail=ih.CANT_WAIT)
    current = ih.load_later(ddb)
    if wait:
        try:
            changed = ih.put_off(current, key, today=today(), version=steward.__version__,   # type: ignore[arg-type]
                                 notice=window_notice.read(ddb, now()))
        except ValueError:
            raise HTTPException(422, detail=ih.CANT_WAIT) from None
    else:
        changed = ih.bring_back(current, key)    # type: ignore[arg-type]
    ih.save_later(ddb, changed)
    return _answer(request, ddb)
