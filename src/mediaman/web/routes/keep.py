"""The Keep link of an email sent before titles were evicted only when a disk needs room.

Such a link keeps nothing now: Keep is an admin's, from mediaman itself, and nothing is deleted
on a date. Its page says so, naming the title the link was for where the link is genuine. The
routes stay, answering every post without changing anything.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from typing import cast

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from starlette.responses import Response

from mediaman.domain.auth.middleware import get_current_admin, get_optional_user_from_token
from mediaman.platform.crypto import sign_poster_url, validate_keep_token
from mediaman.platform.db import get_db
from mediaman.platform.rate_limit import RateLimiter, get_client_ip
from mediaman.shared.format import normalise_media_type
from mediaman.shared.title_path import title_path
from mediaman.web.cookies import read_session_token
from mediaman.web.middleware.rate_limit import refusal
from mediaman.web.repository.library_query import title_ref
from mediaman.web.responses import respond_err
from mediaman.web.routes.download._season import season_name

router = APIRouter()

# Separate rate limiters for GET and POST so an automated prober exhausting one budget cannot
# block the other. Both are bucketed by /24 (v4) / /64 (v6) prefix.
_KEEP_GET_LIMITER = RateLimiter(max_attempts=30, window_seconds=60)
_KEEP_POST_LIMITER = RateLimiter(max_attempts=10, window_seconds=60)

_RETIRED = "This link no longer keeps anything."

__all__ = [
    "router",
]


def _signed_in(request: Request) -> bool:
    token = read_session_token(request)
    return get_optional_user_from_token(token, request=request) is not None


def _item(conn: sqlite3.Connection, media_item_id: str) -> sqlite3.Row | None:
    """The title the link was for: the library's row, else what its last removal recorded."""
    row = conn.execute(
        "SELECT title, media_type, show_title, season_number, plex_rating_key, show_rating_key"
        " FROM media_items WHERE id = ?",
        (media_item_id,),
    ).fetchone()
    if row is not None:
        return cast(sqlite3.Row, row)
    return cast(
        sqlite3.Row | None,
        conn.execute(
            "SELECT d.title, d.media_type, d.title AS show_title, d.season_number,"
            " NULL AS plex_rating_key, NULL AS show_rating_key"
            " FROM deleted_media d JOIN audit_log a ON a.id = d.audit_id"
            " WHERE a.media_item_id = ? ORDER BY d.audit_id DESC LIMIT 1",
            (media_item_id,),
        ).fetchone(),
    )


def _context(request: Request, token: str) -> dict[str, object]:
    """The page of the link *token*: "retired", naming its title where the link is genuine and
    the title known, else "invalid"."""
    signed_in = _signed_in(request)
    payload = validate_keep_token(token, request.app.state.config.secret_key)
    if payload is None:
        return {"state": "invalid", "item": None, "signed_in": signed_in}
    row = _item(get_db(), payload["media_item_id"])
    if row is None:
        return {"state": "retired", "item": None, "signed_in": signed_in}
    kind = normalise_media_type(row["media_type"])
    heading = (row["show_title"] if kind != "movie" else None) or row["title"]
    # Only what the page says: whoever holds the link may read it.
    item = {
        "kind": kind,
        "heading": heading,
        "season_label": season_name(row["season_number"])
        if kind != "movie" and row["season_number"] is not None
        else "",
    }
    key = row["plex_rating_key"]
    # Opened logged out from an email, the poster needs a signed address.
    poster_url = (
        sign_poster_url(key, request.app.state.config.secret_key, whole_days=True) if key else ""
    )
    ref = title_ref("movie", key) if kind == "movie" else title_ref("show", row["show_rating_key"])
    return {
        "state": "retired",
        "item": item,
        "poster_url": poster_url,
        "watch_href": title_path(ref, heading) if ref else "",
        "signed_in": signed_in,
    }


def _page(request: Request, context: Mapping[str, object], status: int = 200) -> HTMLResponse:
    templates = cast(Jinja2Templates, request.app.state.templates)
    return templates.TemplateResponse(request, "keep.html", dict(context), status_code=status)


def _limited(request: Request) -> HTMLResponse:
    page = _page(request, {"state": "limited", "item": None, "signed_in": _signed_in(request)}, 429)
    page.headers["Retry-After"] = "60"
    return page


def _wants_html_form(request: Request) -> bool:
    """True for a browser submitting the old keep page's plain HTML form."""
    content_type = request.headers.get("content-type", "")
    return content_type.startswith(
        "application/x-www-form-urlencoded"
    ) and "text/html" in request.headers.get("accept", "")


@router.get("/keep/{token}", response_class=HTMLResponse)
def keep_page(request: Request, token: str) -> HTMLResponse:
    if not _KEEP_GET_LIMITER.check(get_client_ip(request)):
        return _limited(request)
    if len(token) > 4096:
        return _page(request, {"state": "invalid", "item": None, "signed_in": _signed_in(request)})
    return _page(request, _context(request, token))


@router.post("/keep/{token}", response_class=HTMLResponse)
def keep_submit(request: Request, token: str) -> Response:
    """Keep nothing: a browser posting the old page's form is shown the page that says so.

    CSRF-exempt, as the link is clicked from email clients whose Origin is any webmail host;
    it changes nothing, so there is nothing to forge.
    """
    if not _KEEP_POST_LIMITER.check(get_client_ip(request)):
        return _limited(request)
    if not _wants_html_form(request):
        return respond_err("keep_retired", status=410, message=_RETIRED)
    if len(token) > 4096:
        context = {"state": "invalid", "item": None, "signed_in": _signed_in(request)}
        return _page(request, context, 410)
    return _page(request, _context(request, token), 410)


@router.post("/api/keep/{token}/forever")
def keep_forever(
    request: Request,
    token: str,
    admin: str = Depends(get_current_admin),
) -> JSONResponse:
    """Keep nothing: an admin keeps a title for good from its page in mediaman."""
    address = get_client_ip(request)
    if not _KEEP_POST_LIMITER.check(address):
        limited = respond_err(
            "too_many_requests", status=429, message=refusal(_KEEP_POST_LIMITER, address)
        )
        limited.headers["Retry-After"] = "60"
        return limited
    return respond_err("keep_retired", status=410, message=_RETIRED)
