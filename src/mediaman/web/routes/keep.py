"""Public keep page: token-authenticated snooze for scheduled deletions.

The "forever" keep lives on a separate authenticated, CSRF-protected endpoint (POST
/api/keep/{token}/forever) so the privileged action needs an admin session rather than the
CSRF-exempt public route.

The guarded UPDATE requires action='scheduled_deletion', delete_status='pending' and
token_used=0, so a processed row, or one the deletion pass has claimed, cannot be snoozed. Only
the SHA-256 token hash is stored, and lookups use token_hash, so the plaintext never touches
the database. Verification, parsing and the guarded UPDATE live in
mediaman.services.scheduled_actions.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import cast

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from starlette.responses import Response

from mediaman.core.audit import log_audit
from mediaman.core.format import normalise_media_type
from mediaman.core.time import now_utc, parse_iso_strict_utc
from mediaman.core.title_path import title_path
from mediaman.crypto import sign_poster_url
from mediaman.db import get_db
from mediaman.services.rate_limit import RateLimiter, get_client_ip
from mediaman.services.scheduled_actions import (
    VerifiedKeepAction,
    apply_keep_forever,
    apply_keep_snooze,
    is_keep_token_consumed,
    is_pending,
    lookup_verified_action,
    mark_token_consumed,
    parse_execute_at,
    token_hash,
)
from mediaman.services.scheduled_actions.days_left import days_left
from mediaman.web.auth.middleware import get_current_admin, get_optional_user_from_token
from mediaman.web.cookies import read_session_token
from mediaman.web.middleware.rate_limit import refusal
from mediaman.web.models import ACTION_PROTECTED_FOREVER, VALID_KEEP_DURATIONS
from mediaman.web.repository.library_query import title_ref
from mediaman.web.responses import respond_err, respond_ok
from mediaman.web.routes.download._season import season_name

router = APIRouter()

# Separate rate limiters for GET and POST so an automated prober
# exhausting the GET budget cannot block a legitimate POST (snooze)
# and vice-versa.  Both are bucketed by /24 (v4) / /64 (v6) prefix.
_KEEP_GET_LIMITER = RateLimiter(max_attempts=30, window_seconds=60)
_KEEP_POST_LIMITER = RateLimiter(max_attempts=10, window_seconds=60)


__all__ = [
    "router",
]


class _NotApplied(Exception):
    """Raised to roll a keep's transaction back when its guarded UPDATE matched no row."""


def _consume_keep_token_and_apply(
    conn: sqlite3.Connection,
    *,
    token: str,
    verified: VerifiedKeepAction,
    now: datetime,
    apply: Callable[[], int],
    audit_detail: str,
    actor: str | None,
    audit_action: str = "snoozed",
) -> JSONResponse | None:
    """Run the shared consume-then-apply keep sequence.

    The public snooze and the admin "forever" routes both consume the keep token, run their
    guarded UPDATE and write one audit row in a single transaction, so all three land or
    none do. Only the UPDATE and audit detail differ, so they are injected via apply and
    audit_detail. *actor* is the signed-in person, None when nobody is. A keep that is not applied leaves its token unused.

    Returns a 409 Response when the token was already consumed (concurrent replay) or the
    guarded UPDATE matched no row (the action advanced since the pre-flight check); None on
    success.
    """
    try:
        with conn:
            # False: the token hash was already in keep_tokens_used — concurrent replay. No row
            # updated: it was already token_used=1, or the deletion began since our check.
            if not mark_token_consumed(conn, token, now) or apply() == 0:
                raise _NotApplied
            log_audit(conn, verified.media_item_id, audit_action, audit_detail, actor=actor)
    except _NotApplied:
        return respond_err("already_processed", status=409)
    return None


# The page a browser is shown for a failed keep.
_FAILED_STATES = {
    "already_processed": "used",
    "invalid_or_expired": "invalid",
    "rate_limited": "limited",
}


def _signed_in(request: Request) -> bool:
    token = read_session_token(request)
    return get_optional_user_from_token(token, request=request) is not None


def _wants_html_form(request: Request) -> bool:
    """True for a browser submitting the keep page's plain HTML form."""
    content_type = request.headers.get("content-type", "")
    return content_type.startswith(
        "application/x-www-form-urlencoded"
    ) and "text/html" in request.headers.get("accept", "")


def _submit_failure(
    request: Request,
    error: str,
    status: int,
    token: str = "",
) -> Response:
    """Answer a failed keep post: a readable page for a browser form, JSON otherwise.

    A reused token whose item is now protected shows the protected page, since pressing
    Keep twice (or going back and pressing it again) leaves the item kept. A keep the
    deletion pass came before shows the page that says so.
    """
    if not _wants_html_form(request):
        return respond_err(error, status=status)
    templates = cast(Jinja2Templates, request.app.state.templates)
    if error in ("already_processed", "invalid_or_expired"):
        secret_key = request.app.state.config.secret_key
        # Re-read the row: the one checked before the post may predate the keep.
        row = lookup_verified_action(get_db(), token, secret_key)
        if row is not None:
            context = _keep_context(request, token, row, secret_key)
            if context["state"] == "deleting" or (
                context["state"] == "already_kept" and error == "already_processed"
            ):
                return templates.TemplateResponse(request, "keep.html", context, status_code=status)
    return templates.TemplateResponse(
        request,
        "keep.html",
        {
            "state": _FAILED_STATES.get(error, "error"),
            "item": None,
            "signed_in": _signed_in(request),
        },
        status_code=status,
    )


def _keep_state(row: VerifiedKeepAction, now: datetime) -> str:
    """Name the state the keep page shows for a verified action."""
    if row.delete_status == "deleting" or row.files_gone:
        # Files may already be gone, so neither Keep nor "already kept" is true.
        return "deleting"
    if is_pending(row) and not row.token_used:
        # Even past its date: until the deletion pass claims it, it can be kept.
        return "active"
    # A forever keep leaves the deletion date it replaced on the row.
    ended = parse_execute_at(row.execute_at, default=now) < now
    if ended and row.action != ACTION_PROTECTED_FOREVER:
        return "expired"
    # A keep made elsewhere (Library, whole-show) converts the row and clears
    # token_used, so the row's action says it is kept, not the flag.
    return "already_kept"


def _lengths(execute_at: datetime, now: datetime) -> list[dict[str, object]]:
    """The lengths the page offers: one that ends no later than the day the title leaves would
    keep nothing.

    A post of one of those is not refused: a caller that is no page may send it.
    """
    ends = {d: now + timedelta(days=n) for d, n in VALID_KEEP_DURATIONS.items() if n is not None}
    return [
        {"duration": d, "until": until}
        for d, until in ends.items()
        if until.date() > execute_at.date()
    ]


def _watch_href(row: VerifiedKeepAction, kind: str) -> str:
    """The title's own address on the Watch page, which signing in leads back to."""
    if kind == "movie":
        ref, title = title_ref("movie", row.plex_rating_key), row.title
    else:
        media = (
            get_db()
            .execute(
                "SELECT show_rating_key, show_title FROM media_items WHERE id = ?",
                (row.media_item_id,),
            )
            .fetchone()
        )
        ref = title_ref("show", media["show_rating_key"] if media else None)
        title = (media["show_title"] if media else None) or ""
    return title_path(ref, title) if ref else ""


def _keep_context(
    request: Request, token: str, row: VerifiedKeepAction, secret_key: str
) -> dict[str, object]:
    """Build the keep page's template context for a verified action."""
    now = now_utc()
    execute_at = parse_execute_at(row.execute_at, default=now)
    state = _keep_state(row, now)

    kind = normalise_media_type(row.media_type)
    # Only what the page says: whoever holds the link may read it.
    item = {
        "kind": kind,
        "heading": (row.show_title if kind != "movie" else None) or row.title,
        "season_label": (
            season_name(row.season_number)
            if kind != "movie" and row.season_number is not None
            else ""
        ),
        "snooze_duration": row.snooze_duration,
        "forever": row.action == ACTION_PROTECTED_FOREVER,
    }

    # The page is opened logged out from an email, so the poster needs a signed URL.
    rating_key = row.plex_rating_key
    poster_url = sign_poster_url(rating_key, secret_key, whole_days=True) if rating_key else ""

    return {
        "state": state,
        "item": item,
        # Set on the redirect after a keep, so the page can say what just happened.
        "just_kept": request.query_params.get("kept") == "1",
        "poster_url": poster_url,
        "watch_href": _watch_href(row, kind) if state != "deleting" else "",
        "token": token,
        "signed_in": _signed_in(request),
        "now": now,
        "execute_at": execute_at,
        "days_left": days_left(execute_at, now),
        "snoozed_at": parse_iso_strict_utc(row.snoozed_at),
        "lengths": _lengths(execute_at, now),
    }


@router.get("/keep/{token}", response_class=HTMLResponse)
def keep_page(request: Request, token: str) -> HTMLResponse:
    conn = get_db()
    templates = cast(Jinja2Templates, request.app.state.templates)
    config = request.app.state.config

    if not _KEEP_GET_LIMITER.check(get_client_ip(request)):
        return templates.TemplateResponse(
            request,
            "keep.html",
            {
                "state": "limited",
                "item": None,
                "signed_in": _signed_in(request),
            },
            status_code=429,
            headers={"Retry-After": "60"},
        )
    if len(token) > 4096:
        return templates.TemplateResponse(
            request,
            "keep.html",
            {
                "state": "invalid",
                "item": None,
                "signed_in": _signed_in(request),
            },
        )

    row = lookup_verified_action(conn, token, config.secret_key)

    if row is None:
        return templates.TemplateResponse(
            request,
            "keep.html",
            {
                "state": "invalid",
                "item": None,
                "signed_in": _signed_in(request),
            },
        )

    return templates.TemplateResponse(
        request,
        "keep.html",
        _keep_context(request, token, row, config.secret_key),
    )


@router.post("/keep/{token}", response_class=HTMLResponse)
def keep_submit(request: Request, token: str, duration: str = Form(default="")) -> Response:
    """Apply a snooze via the keep page.

    CSRF-exempt: the route is HMAC-token-authenticated and clicked from email clients, where
    the browser's Origin is whichever webmail host the recipient uses. The exemption is
    opt-in via _CSRF_EXEMPT_ROUTES in mediaman.web, so a sibling POST /keep/... route does
    not inherit it.

    Token invalidation:

    1. HMAC-verify first, so forged tokens never touch the DB.
    2. INSERT the token hash into keep_tokens_used; a suppressed insert means already
      consumed (409).
    3. Update the scheduled action guarded by token_used=0; the rowcount check is a second
      defence against a POST racing step 2.

    duration='forever' is rejected here and must go to POST /api/keep/{token}/forever
    (admin-only, CSRF-protected). Error bodies are deliberately non-informative.
    """
    conn = get_db()
    config = request.app.state.config

    if not _KEEP_POST_LIMITER.check(get_client_ip(request)):
        limited = _submit_failure(request, "rate_limited", 429)
        limited.headers["Retry-After"] = "60"
        return limited
    if len(token) > 4096:
        return _submit_failure(request, "invalid_or_expired", 400)

    # Reject unknown durations early; also reject "forever" — that lives on
    # the admin-only endpoint for privileged users only.
    if duration not in VALID_KEEP_DURATIONS or duration == "forever":
        return _submit_failure(request, "invalid_or_expired", 400)

    # HMAC-verify the token and confirm it maps to an existing action.
    # Any failure here (bad signature, expired payload, row absent) → 400.
    verified = lookup_verified_action(conn, token, config.secret_key)
    if verified is None:
        return _submit_failure(request, "invalid_or_expired", 400)

    now = now_utc()

    # Pre-flight replay check: if the token hash is already in keep_tokens_used,
    # reject immediately with 409 so a sequential replay (after the scheduled_action
    # row's action has been updated) still gets the correct status code.
    if is_keep_token_consumed(conn, token_hash(token)):
        return _submit_failure(request, "already_processed", 409, token)

    # Pre-flight: confirm the action is pending before entering the write
    # transaction — avoids an empty write. An item kept another way since the email went
    # out is answered like a repeat keep, not as a dead link.
    if not is_pending(verified):
        if _keep_state(verified, now) == "already_kept":
            return _submit_failure(request, "already_processed", 409, token)
        return _submit_failure(request, "invalid_or_expired", 400, token)

    # ``duration`` is non-"forever" by the early reject above, so the
    # mapping is guaranteed to yield an int.
    days = cast(int, VALID_KEEP_DURATIONS[duration])

    failure = _consume_keep_token_and_apply(
        conn,
        token=token,
        verified=verified,
        now=now,
        apply=lambda: apply_keep_snooze(
            conn,
            action_id=verified.id,
            duration=duration,
            days=days,
            now=now,
        ),
        audit_detail=f"Kept for {duration}",
        actor=get_optional_user_from_token(read_session_token(request), request=request),
    )
    if failure is not None:
        return _submit_failure(request, "already_processed", 409, token)

    return RedirectResponse(f"/keep/{token}?kept=1", status_code=302)


@router.post("/api/keep/{token}/forever")
def keep_forever(
    request: Request,
    token: str,
    admin: str = Depends(get_current_admin),
) -> JSONResponse:
    """Apply the 'forever' (protected_forever) keep action.

    Admin-only and CSRF-protected (not in the CSRF-exempt list); the public POST
    /keep/{token} returns 400 for duration='forever'. The UPDATE is guarded like the snooze
    path, and the token hash is recorded in keep_tokens_used so replays are rejected even if
    the scheduled_actions row changes concurrently.
    """
    conn = get_db()
    config = request.app.state.config

    address = get_client_ip(request)
    if not _KEEP_POST_LIMITER.check(address):
        limited = respond_err(
            "too_many_requests", status=429, message=refusal(_KEEP_POST_LIMITER, address)
        )
        limited.headers["Retry-After"] = "60"
        return limited
    if len(token) > 4096:
        return respond_err("invalid_or_expired", status=400)

    verified = lookup_verified_action(conn, token, config.secret_key)
    if verified is None:
        return respond_err("invalid_or_expired", status=400)

    now = now_utc()

    # Pre-flight replay check: if the token hash is already in keep_tokens_used,
    # reject immediately with 409 before the is_pending check.
    if is_keep_token_consumed(conn, token_hash(token)):
        return respond_err("already_processed", status=409)

    # Pre-flight check before entering the write transaction.
    if not is_pending(verified):
        if _keep_state(verified, now) == "already_kept":
            return respond_err("already_processed", status=409)
        return respond_err("invalid_or_expired", status=400)

    failure = _consume_keep_token_and_apply(
        conn,
        token=token,
        verified=verified,
        now=now,
        apply=lambda: apply_keep_forever(conn, action_id=verified.id, now=now),
        audit_detail="Kept forever (admin)",
        actor=admin,
        audit_action="kept",
    )
    if failure is not None:
        return failure

    return respond_ok({"state": "protected_forever"})
