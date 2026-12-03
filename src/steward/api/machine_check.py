"""GET /api/machine-check: how this computer runs Steward's jobs (the "This computer" card). Managers of the household
book only (install_manager). It answers what `steward machine-check save` stored, or NOT_MEASURED."""
from fastapi import APIRouter, Depends

from steward.db.directory_models import User
from sqlalchemy.orm import Session

from steward.deps import directory_db, install_manager
from steward.services.machine_check import MachineCheck, load

router = APIRouter(prefix="/api/machine-check")


@router.get("")
def read(me: User = Depends(install_manager), ddb: Session = Depends(directory_db)) -> MachineCheck:
    return load(ddb)
