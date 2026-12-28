"""The Activity pane: its first page of events comes with it, filtered as its query says."""

from __future__ import annotations

from typing import cast

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from starlette.responses import Response

from mediaman.domain.auth.middleware import resolve_page_session
from mediaman.domain.library.personal import history
from mediaman.domain.library.plex_link import sync
from mediaman.web.repository import history as repo
from mediaman.web.routes._history_posters import add_posters
from mediaman.web.routes.history import (
    _FILTER_NAMES,
    _GROUP_LABELS,
    _PAGE_MAX,
    _PER_PAGE_DEFAULT,
    ACTION_LABELS,
    _avatars,
    _filters,
    _items,
    _person,
)

router = APIRouter()


@router.get("/pane/activity", response_class=HTMLResponse)
def activity_pane(request: Request) -> Response:
    resolved = resolve_page_session(request)
    if isinstance(resolved, RedirectResponse):
        return resolved
    username, conn = resolved
    viewer = repo.viewer_for(conn, username)
    if viewer is None:
        return RedirectResponse("/login", status_code=302)

    params = request.query_params
    sync.read_when_opened(conn, request.app.state, username)
    filters = _filters(viewer, **{k: params.get(k, "") for k in _FILTER_NAMES})
    try:
        page = min(max(1, int(params.get("page", 1))), _PAGE_MAX)
    except ValueError:
        page = 1
    listing = history(
        conn,
        viewer,
        page=page,
        per_page=_PER_PAGE_DEFAULT,
        filters=filters,
        event=params.get("event", ""),
    )

    avatars = _avatars(conn, viewer)
    action = filters.action
    chosen = any(params.get(k) for k in (*_FILTER_NAMES, "date"))
    items = _items(conn, viewer, listing.entries)
    add_posters(conn, items)
    templates = cast(Jinja2Templates, request.app.state.templates)
    response = templates.TemplateResponse(
        request,
        "panes/_p_activity.html",
        {
            "username": username,
            "is_admin": viewer.is_admin,
            "items": items,
            "people": [_person(who, avatars) for who in repo.people(conn, viewer)],
            "action_types": [
                (name, label)
                for name, label in _GROUP_LABELS.items()
                if viewer.is_admin or name in repo.OWN_GROUPS
            ],
            "filters": {k: params.get(k, "") for k in ("since", "until")}
            | {"q": filters.q, "user": filters.user, "action": action, "title": filters.title},
            "filter_label": _GROUP_LABELS.get(
                action, ACTION_LABELS.get(action, action.replace("_", " "))
            ),
            "chosen": chosen,
            "page": listing.page,
            "total": listing.total,
            "next_cursor": listing.next_cursor,
        },
    )
    response.headers["Cache-Control"] = "no-store, private"
    return response
