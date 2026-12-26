"""Ask an admin for their passkey before an action that changes something.

Every change an admin asks for is guarded, unless its route is one a viewer may reach too or is
on `_NO_TOUCH`, so that a route added later is guarded without anyone remembering it.
"""

from __future__ import annotations

from starlette.requests import Request
from starlette.responses import Response

from mediaman.domain.auth.reauth import has_recent_reauth
from mediaman.domain.auth.sign_in_policy import proof_needed
from mediaman.platform.db import get_db
from mediaman.web.cookies import read_session_token
from mediaman.web.middleware._asgi import AnswerFirstMiddleware
from mediaman.web.middleware.viewer_guard import (
    _matched_template,
    _viewer_may_reach,
    run_session_check,
)
from mediaman.web.responses import respond_err

#: ``(method, path template)`` of the changes that ask for no touch: each changes no setting,
#: deletes nothing and touches nobody else's account.
_NO_TOUCH: frozenset[tuple[str, str]] = frozenset(
    {
        # Fetching a title.
        ("POST", "/api/downloads/{key}/another"),
        ("POST", "/api/downloads/{key}/copies"),
        ("POST", "/api/downloads/{key}/look"),
        # Keeping a title, and no longer keeping it.
        ("POST", "/api/media/{media_id}/keep"),
        ("POST", "/api/show/{show_rating_key}/keep"),
        ("POST", "/api/media/{media_item_id}/unprotect"),
        ("POST", "/api/show/{show_rating_key}/remove"),
        # What to fetch for one title. Switching off stops a download: the route asks itself.
        ("POST", "/api/watch/manage/{ref}/profile"),
        ("POST", "/api/watch/manage/{ref}/wanted"),
        # Reading again.
        ("POST", "/api/library/sync"),
        ("POST", "/api/engine/downloading/check"),
        ("POST", "/api/engine/downloading/reread"),
        # Hiding a notice.
        ("POST", "/api/settings/ai-budget/dismiss"),
        # A test; its own check for a changed address stays.
        ("POST", "/api/settings/test/{service}"),
    }
)


def touch_refusal(request: Request, username: str) -> Response | None:
    """The 403 answer for an admin who has a passkey to give, or make, and has not; else None.

    An admin for whom the password is what counts is left to the route's own checks.
    """
    if getattr(request.state, "user_role", None) != "admin":
        return None
    conn = get_db()
    if proof_needed(conn, username) not in ("passkey", "make"):
        return None
    if has_recent_reauth(conn, read_session_token(request), username):
        return None
    return respond_err(
        "reauth_required",
        status=403,
        message="Confirm it’s you to do this",
        reauth_required=True,
    )


class AdminTouchMiddleware(AnswerFirstMiddleware):
    """Refuses an admin's change that needs a passkey touch and has none."""

    async def answer(self, request: Request) -> Response | None:
        if request.method in ("GET", "HEAD", "OPTIONS"):
            return None
        # Only ViewerGuardMiddleware sets it, for a signed-in session.
        if getattr(request.state, "user_role", None) != "admin":
            return None
        template = _matched_template(request)
        if (request.method, template) in _NO_TOUCH or _viewer_may_reach(request.method, template):
            return None
        return await run_session_check(touch_refusal, request, request.state.username)
