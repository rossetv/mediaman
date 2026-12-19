"""The old list view's addresses, which lead to All titles."""

from __future__ import annotations

from collections.abc import Mapping
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from starlette.responses import Response

from mediaman.domain.auth.middleware import resolve_admin_page_session

router = APIRouter()

_TYPES = {"movie": "movies", "tv": "tv", "anime": "anime", "kept": "kept"}
_SORTS = {
    "name_asc": "az",
    "name_desc": "az",
    "size_desc": "size",
    "size_asc": "small",
    "watched_desc": "seen",
    "watched_asc": "stalest",
    # Nothing is deleted on a date: the titles soonest to go are those next to be evicted.
    "deletion_asc": "next",
    "deletion_desc": "next",
}


def address_of(params: Mapping[str, str], *, admin: bool = True) -> str:
    """Where a list view of *params* is now: the search when it searched, else All titles with the
    filter and sort of it that there are, for an *admin* or a viewer."""
    q = (params.get("q") or "").strip()[:200]
    if q:
        return f"/search?{urlencode({'q': q})}"
    to: dict[str, str] = {}
    kind = _TYPES.get(params.get("type") or "")
    if kind and (admin or kind != "kept"):
        to["type"] = kind
    sort = _SORTS.get(params.get("sort") or "")
    if sort and (admin or sort == "az"):
        to["sort"] = sort
    return "/all/library" + (f"?{urlencode(to)}" if to else "")


@router.get("/watch/list")
def watch_list(request: Request) -> Response:
    resolved = resolve_admin_page_session(request)
    if isinstance(resolved, RedirectResponse):
        return resolved
    return RedirectResponse(address_of(request.query_params), status_code=302)
