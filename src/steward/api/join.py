"""Joining by an invite link (simple install project 5): the routes over auth/join_links.py.

The invitee's routes need no sign-in and answer only at the passkey host over https (decision 14), since the passkey
they make is the only way the new member signs in: anywhere else they answer 409 not_here before the token is read.
Each counts toward one per-address limit. POST /api/join checks the passkey before anything is written, so a failed
passkey leaves the link usable, then uses the link, stores the passkey and commits once.

A manager's routes sit under /api/books/{slug} (open_book, so a viewer gets 403) and refuse a Sample. The token leaves
Steward once, inside the link in the 201 that made it. Nothing here logs the token, the name or the credential."""
import json
import logging

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from steward.api.auth import require_current_password
from steward.api.body import bad, json_object
from steward.api.passkeys import EXPIRED, NOT_HERE, UNCHECKED, here
from steward.auth import cookies, devices, join_links, passkeys as pk, sessions
from steward.auth.ratelimit import JOIN, limit
from steward.books.service import MemberRefused
from steward.db.directory_models import Passkey, User
from steward.deps import BookContext, current_user, directory_db, now, open_book, real_book_only

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/join", dependencies=[Depends(limit("join", JOIN))])
book_router = APIRouter(prefix="/api/books/{slug}", dependencies=[Depends(open_book), Depends(real_book_only)])

TAKEN = {"error": "This passkey is already registered."}
ENTER_PASSWORD = "Enter your current password."


def _settings(request: Request):
    return request.app.state.settings


def _rp(request: Request) -> pk.RelyingParty:
    return pk.relying_party(_settings(request).base_url)


def _only_here(request: Request) -> None:
    """At the passkey host, over https: where the passkey made here binds to the address the phone keeps using."""
    if not (here(request) and join_links.ready(_settings(request).base_url)):
        raise HTTPException(409, detail={"error": NOT_HERE.format(address=_rp(request).origin), "code": "not_here"})


def _open(ddb: Session, token: object) -> join_links.Opened:
    try:
        return join_links.open_link(ddb, token, now())
    except join_links.LinkGone:
        raise bad(join_links.GONE, 404) from None


def _name(opened: join_links.Opened, name: object) -> str:
    """The name someone new typed, checked before a passkey is made; an invite again keeps the person's."""
    if opened.again:
        return opened.name
    try:
        return join_links.clean_name(name)
    except MemberRefused as e:
        raise bad(str(e)) from None


@router.post("/check")
def check(request: Request, body: dict = Depends(json_object), ddb: Session = Depends(directory_db)):
    _only_here(request)
    opened = _open(ddb, body.get("token"))
    out = {"book": opened.book.name, "inviter": opened.inviter, "name": opened.name, "again": opened.again}
    ddb.rollback()
    return out


@router.post("/options")
def join_options(request: Request, body: dict = Depends(json_object), ddb: Session = Depends(directory_db)):
    _only_here(request)
    opened = _open(ddb, body.get("token"))
    name = _name(opened, body.get("name"))
    row = opened.row
    # The handle is the id the account has, or will have: someone new is a User never added, so nothing is written.
    person = ddb.get(User, row.user_id) if opened.again else None
    if person is None:
        person = User(id=row.user_id, username=join_links.username_from(ddb, name), display_name=name)
    options_json, challenge = pk.registration_options(_rp(request), person, [])   # again: their passkeys are gone
    ddb.rollback()
    return {"options": json.loads(options_json),
            "challenge_id": request.app.state.challenges.put(challenge, "join", row.id)}


@router.post("", status_code=201)
def join(request: Request, response: Response, body: dict = Depends(json_object),
         ddb: Session = Depends(directory_db)):
    _only_here(request)
    challenge_id, credential = body.get("challenge_id"), body.get("credential")
    found = request.app.state.challenges.pop(challenge_id, "join") if isinstance(challenge_id, str) else None
    if found is None:
        raise HTTPException(400, detail=EXPIRED)
    opened = _open(ddb, body.get("token"))
    if found[1] != opened.row.id:          # a challenge made for another link
        raise HTTPException(400, detail=EXPIRED)
    name = _name(opened, body.get("name"))
    if not isinstance(credential, dict):
        raise HTTPException(400, detail=UNCHECKED)
    try:
        cred_id, public_key, sign_count = pk.verify_registration(_rp(request), credential, found[0])
    except pk.VerifyFailed:                # its text may quote the credential, so only the link's row id is logged
        log.warning("passkey registration failed joining by link %s", opened.row.id)
        raise HTTPException(400, detail=UNCHECKED) from None
    if ddb.scalar(select(Passkey.id).where(Passkey.credential_id == cred_id)) is not None:
        raise HTTPException(409, detail=TAKEN)
    book = {"slug": opened.book.slug, "name": opened.book.name}
    t = now()
    label = body.get("device_label") if isinstance(body.get("device_label"), str) else ""
    try:
        person = join_links.claim(ddb, opened, name, t)
    except join_links.LinkGone:
        ddb.rollback()
        raise bad(join_links.GONE, 404) from None
    ddb.add(Passkey(user_id=person.id, credential_id=cred_id, public_key=public_key, sign_count=sign_count,
                    label=pk.clean_label(label) or "Passkey", created_at=t))
    try:
        ddb.commit()
    except IntegrityError:                 # the same passkey registered at the same moment: nothing is kept
        ddb.rollback()
        raise HTTPException(409, detail=TAKEN) from None
    days = _settings(request).session_days
    token, _ = sessions.create_session(ddb, person, (label.strip() or request.headers.get("user-agent", ""))[:120],
                                       t, days)   # commits
    cookies.set_session(request, response, token, days * 86400)
    devices.signed_in(request, response, person)
    return {"book": book}


def _issued(i: join_links.Issued) -> JSONResponse:
    return JSONResponse({"id": i.id, "link": i.link, "expires_at": i.expires_at.isoformat(), "name": i.name,
                         "role": i.role, "again": i.again}, status_code=201)


def _phone_off() -> HTTPException:
    return HTTPException(409, detail={"error": join_links.PHONE_OFF, "code": "phone_off"})


@book_router.post("/join-links", status_code=201)
def make_link(request: Request, body: dict = Depends(json_object), ctx: BookContext = Depends(open_book),
              me: User = Depends(current_user), ddb: Session = Depends(directory_db)):
    try:
        issued = join_links.issue(ddb, _settings(request).base_url, ctx.book.id, body.get("name"),
                                  body.get("role", "viewer"), by=me.id, now=now())
    except join_links.NotReady:
        raise _phone_off() from None
    except MemberRefused as e:
        raise bad(str(e), e.status) from None
    ddb.commit()
    return _issued(issued)


@book_router.post("/members/{user_id}/join-link", status_code=201)
def invite_again(user_id: int, request: Request, body: dict = Depends(json_object),
                 ctx: BookContext = Depends(open_book), me: User = Depends(current_user),
                 ddb: Session = Depends(directory_db)):
    """A lost phone: the person's passkeys go and they are signed out everywhere now, so it asks for the manager's
    password first (after phone access, so a try that can't make a link isn't charged)."""
    base = _settings(request).base_url
    if not join_links.ready(base):
        raise _phone_off()
    password = body.get("current_password")
    if not isinstance(password, str) or not password:
        raise HTTPException(403, detail={"error": ENTER_PASSWORD, "field": "current_password"})
    require_current_password(request, ddb, me, password, now())
    try:
        issued = join_links.issue_again(ddb, base, ctx.book.id, user_id, by=me.id, now=now())
    except MemberRefused as e:
        raise bad(str(e), e.status) from None
    ddb.commit()
    return _issued(issued)


@book_router.delete("/join-links/{join_id}", status_code=204)
def cancel_link(join_id: int, ctx: BookContext = Depends(open_book), me: User = Depends(current_user),
                ddb: Session = Depends(directory_db)):
    try:
        join_links.cancel(ddb, ctx.book.id, join_id, by=me.id)
    except MemberRefused as e:
        raise bad(str(e), e.status) from None
    ddb.commit()
    return Response(status_code=204)
