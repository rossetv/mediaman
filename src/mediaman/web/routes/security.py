"""Passkeys, recovery codes and two-step sign-in: the page that makes a passkey and Security's calls.

A session still to make a passkey (``enrol``) asks nothing further of its person for the calls
that finish it. Every other change needs a recent proof, the rename of a new passkey aside.
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import timedelta
from typing import Any, cast

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, ConfigDict, Field
from starlette.responses import Response

from mediaman.domain.auth._token_hashing import hash_token
from mediaman.domain.auth.known_device import set_known_device
from mediaman.domain.auth.middleware import LANDING_PATH, get_current_user, resolve_page_session
from mediaman.domain.auth.passkeys import (
    PasskeyError,
    list_for,
    register,
    register_options,
    remove,
)
from mediaman.domain.auth.password_hash import get_user_role
from mediaman.domain.auth.reauth import (
    grant_recent_reauth,
    has_fresh_reauth,
    revoke_reauth,
)
from mediaman.domain.auth.return_path import safe_return_path
from mediaman.domain.auth.second_step import (
    codes_left,
    codes_to_be_replaced,
    codes_to_save,
    confirm_two_step,
    make_codes,
    mark_saved,
    start_two_step,
    stop_two_step,
)
from mediaman.domain.auth.session_store import (
    Carried,
    SessionEnded,
    carried,
    create_session,
    device_word,
    remembered_until,
    set_session_passkey,
)
from mediaman.domain.auth.sign_in_policy import (
    codes_saved,
    has_passkey,
    passkey_site,
    two_step_on,
)
from mediaman.domain.mail.passkey_added import mail_passkey_added
from mediaman.domain.setup.progress import read_progress
from mediaman.domain.tv.cast.tickets import get_ticket_store
from mediaman.platform.db import get_db
from mediaman.platform.db.connection import write_transaction
from mediaman.platform.rate_limit import get_client_ip
from mediaman.shared.audit import security_event
from mediaman.shared.time import now_utc
from mediaman.web.cookies import is_request_secure, require_session_token, set_session_cookie
from mediaman.web.responses import respond_err, respond_ok
from mediaman.web.routes.plex_link import carry_attempt

logger = logging.getLogger(__name__)

router = APIRouter()

#: How long after a passkey is made its suggested name may be changed.
_RENAME_WINDOW = timedelta(minutes=10)


def _signed_out() -> JSONResponse:
    # No cookie is cleared: a request that lost a race must not undo the winner's new one.
    return respond_err("not_authenticated", status=401)


def _may_change(
    conn: sqlite3.Connection, username: str, token: str, *, enrol_may: bool = False
) -> Carried | JSONResponse:
    """The session's state, or the refusal: it has ended, or has given no proof in the last
    few minutes.
    """
    kept = carried(conn, token)
    if kept is None:
        return _signed_out()
    if kept.stage == "enrol" and enrol_may:
        return kept
    if not has_fresh_reauth(conn, token, username):
        return respond_err("reauth_required", status=403, reauth_required=True)
    return kept


def _is_viewer(conn: sqlite3.Connection, username: str) -> bool:
    return get_user_role(conn, username) == "viewer"


def _next_page(conn: sqlite3.Connection, username: str, asked: str) -> str:
    target = safe_return_path(asked)
    if target and not target.startswith("/make-passkey"):
        return target
    if get_user_role(conn, username) == "admin" and not read_progress(conn)["finished"]:
        return "/setup"
    return LANDING_PATH


def _finish(request: Request, conn: sqlite3.Connection, username: str, token: str) -> str | None:
    """Replace the ``enrol`` session that is done with a ``full`` one and return its token.

    None when the session had ended: nothing is made, so of two requests at once one succeeds.
    """
    kept = carried(conn, token)
    if kept is None:
        return None
    client_ip = get_client_ip(request)
    try:
        new = create_session(
            conn,
            username,
            user_agent=request.headers.get("user-agent", ""),
            client_ip=client_ip,
            remember=kept.remember,
            passkey_id=kept.passkey_id,
            replaces=token,
        )
    except SessionEnded:
        return None
    revoke_reauth(conn, token)
    grant_recent_reauth(conn, new, username, method="passkey")
    carry_attempt(token, new)
    get_ticket_store().move(hash_token(token), hash_token(new))
    return new


def _with_session(
    request: Request, response: Response, conn: sqlite3.Connection, username: str, token: str
) -> Response:
    set_session_cookie(
        response, token, secure=is_request_secure(), ends_at=remembered_until(conn, token)
    )
    set_known_device(request, response, conn, username, token)
    return response


@router.get("/make-passkey", response_class=HTMLResponse)
def make_passkey_page(
    request: Request, next_page: str = Query(default="", alias="next")
) -> Response:
    resolved = resolve_page_session(request)
    if isinstance(resolved, RedirectResponse):
        return resolved
    username, conn = resolved
    token = require_session_token(request)
    kept = carried(conn, token)
    target = _next_page(conn, username, next_page)
    if kept is None or kept.stage != "enrol":
        return RedirectResponse(target, status_code=302)

    if kept.passkey_id is None:
        step = "make-again" if has_passkey(conn, username) else "make"
    elif not codes_saved(conn, username):
        step = "codes"
    else:
        # Done already: the codes were saved from another sign-in.
        new = _finish(request, conn, username, token)
        if new is None:
            return RedirectResponse("/login", status_code=302)
        return _with_session(
            request, RedirectResponse(target, status_code=302), conn, username, new
        )

    site = passkey_site(conn)
    passkeys = [p for p in list_for(conn, username) if site is not None and p.rp_id == site.rp_id]
    templates = cast(Jinja2Templates, request.app.state.templates)
    return templates.TemplateResponse(
        request,
        "make_passkey.html",
        {
            "step": step,
            "username": username,
            "codes_left": codes_left(conn, username),
            "codes_replaced": codes_to_be_replaced(conn, username),
            "next": target,
            "site": site,
            "at_site": site is not None and request.url.hostname == site.rp_id,
            # A second one is advised once the codes are saved, to who then has only one.
            "advise_second": len(passkeys) + (step != "codes") == 1,
            "passkey": passkeys[0].name if passkeys else "",
        },
    )


@router.get("/api/account/security")
def security(
    request: Request,
    username: str = Depends(get_current_user),
    token: str = Depends(require_session_token),
) -> Response:
    conn = get_db()
    kept = carried(conn, token)
    if kept is None:
        return _signed_out()
    site = passkey_site(conn)
    return JSONResponse(
        {
            "passkeys": [
                {
                    "public_id": p.public_id,
                    "name": p.name,
                    "added": p.created_at,
                    "last_used": p.last_used_at,
                    "this_device": p.id == kept.passkey_id,
                    "can_remove": p.can_remove,
                }
                for p in list_for(conn, username)
            ],
            "site": None if site is None else site.rp_id,
            "origin": None if site is None else site.origin,
            "at_site": site is not None and request.url.hostname == site.rp_id,
            "codes_left": codes_left(conn, username),
            "codes_saved": codes_saved(conn, username),
            "two_step": two_step_on(conn, username),
            "role": get_user_role(conn, username),
        }
    )


# -- passkeys -----------------------------------------------------------------


class _NewPasskey(BaseModel):
    id: str = Field(max_length=200)
    credential: dict[str, Any]


class _Name(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=40)


def _passkey_refused(exc: PasskeyError) -> JSONResponse:
    logger.info("auth.passkey_not_made cause=%s", exc)
    return respond_err(
        "passkey_refused", status=400, message="That passkey could not be made. Try again."
    )


def _already_made(kept: Carried) -> JSONResponse | None:
    """An ``enrol`` sign-in makes one passkey."""
    if kept.stage == "enrol" and kept.passkey_id is not None:
        return respond_err("already_made", status=409)
    return None


@router.post("/api/account/passkeys/options")
def passkey_options(
    username: str = Depends(get_current_user), token: str = Depends(require_session_token)
) -> Response:
    conn = get_db()
    kept = _may_change(conn, username, token, enrol_may=True)
    if isinstance(kept, JSONResponse):
        return kept
    refusal = _already_made(kept)
    if refusal is not None:
        return refusal
    try:
        challenge_id, public_key = register_options(conn, username, session_token=token)
    except PasskeyError as exc:
        return _passkey_refused(exc)
    return JSONResponse({"id": challenge_id, "publicKey": public_key})


def _suggested_name(credential: dict[str, Any], user_agent: str, taken: set[str]) -> str:
    """What to call a new passkey: the device it was made on, or what it was made on instead."""
    response = credential.get("response")
    transports = response.get("transports") if isinstance(response, dict) else None
    transports = transports if isinstance(transports, list) else []
    attachment = credential.get("authenticatorAttachment")
    elsewhere = attachment == "cross-platform" or (
        attachment != "platform" and bool(transports) and "internal" not in transports
    )
    if elsewhere:
        name = "Phone or tablet" if "hybrid" in transports else "Security key"
    else:
        word = device_word(user_agent)
        name = word if word in ("iPhone", "iPad", "Mac") else word.capitalize()
    unique, number = name, 1
    while unique in taken:
        number += 1
        unique = f"{name} {number}"
    return unique


@router.post("/api/account/passkeys")
def add_passkey(
    request: Request,
    body: _NewPasskey,
    username: str = Depends(get_current_user),
    token: str = Depends(require_session_token),
) -> Response:
    conn = get_db()
    kept = _may_change(conn, username, token, enrol_may=True)
    if isinstance(kept, JSONResponse):
        return kept
    refusal = _already_made(kept)
    if refusal is not None:
        return refusal
    taken = {p.name for p in list_for(conn, username)}
    try:
        made = register(
            conn,
            username,
            challenge_id=body.id,
            credential=body.credential,
            session_token=token,
            name=_suggested_name(body.credential, request.headers.get("user-agent", ""), taken),
        )
    except PasskeyError as exc:
        return _passkey_refused(exc)
    # A full sign-in stays on the passkey it used, so that removing that one still ends it.
    if kept.stage == "enrol":
        set_session_passkey(conn, token, made.id)
    security_event(
        conn,
        event="passkey.added",
        actor=username,
        ip=get_client_ip(request),
        detail={"name": made.name},
    )
    mail_passkey_added(username, name=made.name, secret_key=request.app.state.config.secret_key)

    enrol = kept.stage == "enrol"
    needs_codes = enrol or not _is_viewer(conn, username) or two_step_on(conn, username)
    step = "codes" if needs_codes and not codes_saved(conn, username) else "done"
    response = JSONResponse(
        {"passkey": {"public_id": made.public_id, "name": made.name}, "next": step}
    )
    if not (enrol and step == "done"):
        return response
    new = _finish(request, conn, username, token)
    if new is None:
        return _signed_out()
    return _with_session(request, response, conn, username, new)


@router.put("/api/account/passkeys/{public_id}/name")
def rename_passkey(
    public_id: str, body: _Name, username: str = Depends(get_current_user)
) -> Response:
    """The one change of name offered just after a passkey is made."""
    if not body.name.isprintable():
        return respond_err("bad_name", status=422, message="Use letters, numbers and spaces.")
    conn = get_db()
    mine = "public_id = ? AND user_id = (SELECT id FROM admin_users WHERE username = ?)"
    since = (now_utc() - _RENAME_WINDOW).isoformat()
    with write_transaction(conn):
        renamed = conn.execute(
            f"UPDATE passkeys SET name = ? WHERE {mine} AND created_at > ?",
            (body.name, public_id, username, since),
        ).rowcount
        found = (
            renamed
            or conn.execute(
                f"SELECT 1 FROM passkeys WHERE {mine}", (public_id, username)
            ).fetchone()
        )
    if renamed:
        return respond_ok()
    if not found:
        return respond_err("not_found", status=404)
    return respond_err("too_late", status=409, message="This passkey’s name can’t be changed now.")


@router.delete("/api/account/passkeys/{public_id}")
def remove_passkey(
    request: Request,
    public_id: str,
    username: str = Depends(get_current_user),
    token: str = Depends(require_session_token),
) -> Response:
    conn = get_db()
    kept = _may_change(conn, username, token)
    if isinstance(kept, JSONResponse):
        return kept
    passkey = next((p for p in list_for(conn, username) if p.public_id == public_id), None)
    if passkey is None:
        return respond_err("not_found", status=404)
    # Read first: the removal ends these, and what they are casting has to end with them.
    others = conn.execute(
        "SELECT token_hash FROM admin_sessions WHERE passkey_id = ? AND token_hash != ?",
        (passkey.id, hash_token(token)),
    ).fetchall()
    outcome = remove(conn, username, public_id, keep_session=token)
    if outcome == "missing":
        return respond_err("not_found", status=404)
    if outcome == "last":
        return respond_err(
            "last_passkey",
            status=409,
            message="An admin keeps a passkey for this address. Add another before you remove this one.",
        )
    for other in others:
        get_ticket_store().drop_session(other["token_hash"])
    security_event(
        conn,
        event="passkey.removed",
        actor=username,
        ip=get_client_ip(request),
        detail={"name": passkey.name},
    )
    return respond_ok()


# -- recovery codes -----------------------------------------------------------


class _Saved(BaseModel):
    id: str = Field(max_length=64)


@router.post("/api/account/recovery-codes")
def new_codes(
    request: Request,
    username: str = Depends(get_current_user),
    token: str = Depends(require_session_token),
) -> Response:
    """A new set; a sign-in with codes still to save is given that same set each time."""
    conn = get_db()
    secret_key = request.app.state.config.secret_key
    kept = _may_change(conn, username, token, enrol_may=True)
    if isinstance(kept, JSONResponse):
        return kept
    if kept.stage == "enrol":
        waiting = None if kept.passkey_id is None else codes_to_save(conn, username, secret_key)
        if waiting is None:
            return respond_err("not_now", status=409)
        codes, made = waiting
    elif _is_viewer(conn, username) and not two_step_on(conn, username):
        return respond_err(
            "no_codes_needed", status=409, message="Turn on two-step sign-in to get recovery codes."
        )
    else:
        codes, made = make_codes(conn, username, secret_key), True
    if made:
        security_event(conn, event="codes.made", actor=username, ip=get_client_ip(request))
    return JSONResponse({"codes": list(codes.codes), "id": codes.id})


@router.post("/api/account/recovery-codes/saved")
def codes_were_saved(
    request: Request,
    body: _Saved,
    username: str = Depends(get_current_user),
    token: str = Depends(require_session_token),
) -> Response:
    conn = get_db()
    kept = _may_change(conn, username, token, enrol_may=True)
    if isinstance(kept, JSONResponse):
        return kept
    if kept.stage == "enrol" and kept.passkey_id is None:
        return respond_err("not_now", status=409)
    if not mark_saved(conn, username, body.id):
        return respond_err("codes_replaced", status=409)
    if kept.stage != "enrol":
        return respond_ok()
    new = _finish(request, conn, username, token)
    if new is None:
        return _signed_out()
    return _with_session(request, respond_ok(), conn, username, new)


# -- the authenticator app ----------------------------------------------------


class _Code(BaseModel):
    code: str = Field(max_length=32)


def _admin_at_site(conn: sqlite3.Connection, username: str) -> JSONResponse | None:
    """An admin uses a passkey wherever passkeys work, never the authenticator app."""
    if _is_viewer(conn, username) or passkey_site(conn) is None:
        return None
    return respond_err(
        "admins_use_passkeys",
        status=409,
        message="Admins sign in with a passkey, so two-step sign-in is not offered.",
    )


def _two_step_refusal(conn: sqlite3.Connection, username: str, token: str) -> JSONResponse | None:
    kept = _may_change(conn, username, token)
    return kept if isinstance(kept, JSONResponse) else _admin_at_site(conn, username)


@router.post("/api/account/two-step")
def start_two_step_sign_in(
    request: Request,
    username: str = Depends(get_current_user),
    token: str = Depends(require_session_token),
) -> Response:
    conn = get_db()
    refusal = _two_step_refusal(conn, username, token)
    if refusal is not None:
        return refusal
    started = start_two_step(conn, username, request.app.state.config.secret_key)
    if started is None:
        return respond_err("already_on", status=409)
    secret, uri = started
    return JSONResponse({"secret": secret, "uri": uri})


@router.post("/api/account/two-step/confirm")
def confirm_two_step_sign_in(
    request: Request,
    body: _Code,
    username: str = Depends(get_current_user),
    token: str = Depends(require_session_token),
) -> Response:
    conn = get_db()
    refusal = _two_step_refusal(conn, username, token)
    if refusal is not None:
        return refusal
    result = confirm_two_step(conn, username, body.code, request.app.state.config.secret_key)
    if not result.ok:
        if result.locked_minutes:
            return respond_err("locked", status=429, minutes=result.locked_minutes)
        return respond_err("wrong_code", status=400)
    security_event(conn, event="two_step.on", actor=username, ip=get_client_ip(request))
    return JSONResponse({"codes": list(result.codes), "id": result.codes_id})


@router.delete("/api/account/two-step")
def stop_two_step_sign_in(
    request: Request,
    username: str = Depends(get_current_user),
    token: str = Depends(require_session_token),
) -> Response:
    conn = get_db()
    kept = _may_change(conn, username, token)
    if isinstance(kept, JSONResponse):
        return kept
    # The recovery codes go with two-step, and an admin with a passkey relies on them.
    if not _is_viewer(conn, username) and has_passkey(conn, username):
        return respond_err(
            "codes_needed",
            status=409,
            message="Your recovery codes are how you get in without your passkey, "
            "so two-step sign-in stays on.",
        )
    if not stop_two_step(conn, username):
        return respond_err("not_on", status=409)
    security_event(conn, event="two_step.off", actor=username, ip=get_client_ip(request))
    return respond_ok()
