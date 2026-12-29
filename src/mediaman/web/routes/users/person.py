"""One person's page, for admins: what it shows, their weekly email and signing them out."""

from __future__ import annotations

import logging
import sqlite3

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, StrictBool
from starlette.responses import Response

from mediaman.domain.auth._password_hash_helpers import _sanitise_log_field
from mediaman.domain.auth.middleware import get_current_admin
from mediaman.domain.auth.oauth import store as oauth_store
from mediaman.domain.auth.password_hash import list_users
from mediaman.domain.auth.session_store import destroy_all_sessions_for, list_sessions_for
from mediaman.domain.auth.user_crud import find_username_by_user_id
from mediaman.domain.downloads import titles
from mediaman.domain.mail.choices import set_choices
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit import get_client_ip
from mediaman.shared.audit import security_event
from mediaman.web.cookies import read_session_token
from mediaman.web.history_text import scrub_control
from mediaman.web.repository import history
from mediaman.web.repository import tv as tvs
from mediaman.web.repository.avatars import avatar_urls
from mediaman.web.responses import not_found, respond_err, respond_ok
from mediaman.web.routes._ids import RowId
from mediaman.web.routes.tv import end_plays_of, leave_every_tv
from mediaman.web.routes.users.crud import _reserve
from mediaman.web.routes.users.rate_limits import _SESSIONS_REVOKE_LIMITER
from mediaman.web.routes.watch.pages import poster_url

logger = logging.getLogger(__name__)

router = APIRouter()

#: How many titles watched lately the page shows.
_WATCHED_SHOWN = 5


class _WeeklyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    on: StrictBool


def _watched_lately(conn: sqlite3.Connection, admin: str, username: str) -> list[dict[str, object]]:
    """The last titles *username* played, newest first, a show once."""
    viewer = history.viewer_for(conn, admin)
    if viewer is None:
        return []
    theirs = history.Filters(user=history.Who("account", username).value, action=history.PLAYS)
    found: dict[tuple[str, str], dict[str, object]] = {}
    cursor = None
    while True:
        page = history.history_page(
            conn, viewer, theirs, cursor=cursor, per_page=history.PER_PAGE_MAX
        )
        for play in page.entries:
            if not isinstance(play, history.Play):
                continue
            found.setdefault(
                (play.media_type, play.title_key or play.title),
                {
                    "title": scrub_control(play.title),
                    "poster_url": poster_url(play.title_key) if play.title_key else None,
                    "at": play.created_at,
                },
            )
        cursor = page.next_cursor
        # A page of plays can be one show's alone.
        if cursor is None or len(found) >= _WATCHED_SHOWN:
            break
    return list(found.values())[:_WATCHED_SHOWN]


@router.get("/api/users/{user_id}/page")
def api_person_page(
    user_id: RowId, request: Request, admin: str = Depends(get_current_admin)
) -> Response:
    """All a person's page shows. What they asked for is told as their own Downloads lists it."""
    conn = get_db()
    person = next((user for user in list_users(conn) if user["id"] == user_id), None)
    if person is None:
        return not_found()
    username = person["username"]
    secret_key = request.app.state.config.secret_key
    return respond_ok(
        {
            "id": user_id,
            "username": username,
            "avatar_url": avatar_urls(conn, [user_id])[user_id],
            "role": person["role"],
            "email": person["email"],
            "created_at": person["created_at"],
            "watched": _watched_lately(conn, admin, username),
            "asked": titles.answer(conn, secret_key, username, admin=False)["items"],
            "weekly": person["notify_weekly"] if person["email"] else None,
            "devices": len(list_sessions_for(conn, username)),
            "tvs": [tv.name for tv in tvs.owned(conn, username)],
            "claudes": len(oauth_store.list_connections(conn, user_id)),
        }
    )


@router.put("/api/users/{user_id}/weekly")
def api_set_person_weekly(
    user_id: RowId, body: _WeeklyBody, admin: str = Depends(get_current_admin)
) -> Response:
    """The weekly email switch of the person's own Profile, set for them."""
    conn = get_db()
    username = find_username_by_user_id(conn, user_id)
    if username is None or not set_choices(conn, username, weekly=body.on):
        return not_found()
    logger.info(
        "user.weekly_set actor=%s target=%s on=%s",
        _sanitise_log_field(admin),
        _sanitise_log_field(username),
        body.on,
    )
    return respond_ok({"on": body.on})


@router.post("/api/users/{user_id}/sign-out")
def api_sign_person_out(
    user_id: RowId,
    request: Request,
    admin: str = Depends(get_current_admin),
    session_token: str | None = Depends(read_session_token),
) -> Response:
    """Sign another person out of everything that "Sign out other devices" reaches for oneself:
    browsers, paired TVs and connected Claudes. Their password stays. Requires a recent reauth
    ticket.
    """
    reserved = _reserve(
        request,
        _SESSIONS_REVOKE_LIMITER,
        admin,
        session_token,
        "user.sign_out",
        audited=True,
        target_id=user_id,
        what="Too many tries.",
    )
    if isinstance(reserved, Response):
        return reserved
    conn = get_db()
    username = find_username_by_user_id(conn, user_id)
    if username is None:
        _SESSIONS_REVOKE_LIMITER.release(admin, reserved)
        return respond_err("not_found", status=404, message="User not found")
    if username == admin:
        _SESSIONS_REVOKE_LIMITER.release(admin, reserved)
        return respond_err(
            "cannot_sign_out_self",
            status=400,
            message="Sign your own devices out on your Profile",
        )
    ended = len(list_sessions_for(conn, username))
    destroy_all_sessions_for(conn, username)
    # Recorded before the TVs, so that a failure there does not leave the sign-out untold.
    security_event(
        conn,
        event="user.signed_out",
        actor=admin,
        ip=get_client_ip(request),
        detail={"target_username": username, "revoked": ended},
    )
    end_plays_of(username, by=admin)
    leave_every_tv(request, username, by=admin)
    logger.info(
        "user.signed_out actor=%s target=%s revoked=%d",
        _sanitise_log_field(admin),
        _sanitise_log_field(username),
        ended,
    )
    return respond_ok({"revoked": ended})
