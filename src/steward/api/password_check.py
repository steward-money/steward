"""Simple install spec 7.4: the password field's meter asks whether what's typed is on the list of common and leaked
passwords, so it can say so before the form is sent. The answer is the same check every password set gets
(users.check_new_password); this only reads it, in Steward's own process, against the list inside Steward (claim S19).

It needs no sign-in, since the setup and reset pages have none, and it passes the first-run gate (api/first_run.py).
It is limited per device (ratelimit.PASSWORD_CHECK), and, like every write, taken only from Steward's own pages
(api/origin.py). Nothing here logs, and the request log writes the route's template only (steward/logs.py)."""
from fastapi import APIRouter, Depends

from steward.api.body import NOT_UNDERSTOOD, bad, json_object
from steward.auth.common_passwords import is_common
from steward.auth.ratelimit import PASSWORD_CHECK, limit

router = APIRouter()


@router.post("/api/password-check", dependencies=[Depends(limit("password-check", PASSWORD_CHECK))])
def password_check(body: dict = Depends(json_object)):
    password = body.get("password")
    if not isinstance(password, str):
        raise bad(NOT_UNDERSTOOD)
    return {"common": is_common(password)}
