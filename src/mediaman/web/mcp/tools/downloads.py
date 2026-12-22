"""Tools for the download queue: ask for a title, see what is coming, cancel or retry."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import CallToolResult
from pydantic import Field

from mediaman.domain.media_actions import jobs
from mediaman.domain.media_actions import requests as media_requests
from mediaman.domain.media_actions.jobs import JobError
from mediaman.domain.media_actions.seasons import SeasonPicks
from mediaman.platform.db import get_db
from mediaman.shared.time import now_utc
from mediaman.web.mcp import confirm
from mediaman.web.mcp.caller import current_caller
from mediaman.web.mcp.registry import ok, page_of, plural, refusal, tool
from mediaman.web.mcp.tools import _shared
from mediaman.web.routes._ids import TMDB_ID_MAX
from mediaman.web.routes.downloads_act import _ITEM_ACTION_LIMITER

_CANCEL = "cancel_download"


@tool(role="any", twin="POST /api/search/download")
def request(
    kind: Literal["movie", "tv"],
    tmdb_id: Annotated[int, Field(ge=1, le=TMDB_ID_MAX)],
    title: Annotated[str, Field(min_length=1, max_length=256)],
    seasons: Annotated[list[int] | None, Field(max_length=100)] = None,
) -> CallToolResult:
    """Request a movie or a show to be downloaded, as the Download button does.

    Use it for "download this", "get me that show" or "download some movies I'd like": find
    the titles with the discover tools, then call this once per title with its kind, tmdb_id
    and title. For a show, seasons lists the season numbers to get; leave it out for all of
    them. Same limits and checks as the web.
    """
    caller = current_caller()
    if kind == "movie" and seasons:
        return refusal("Seasons only apply to shows. Ask again without seasons.")
    picks = SeasonPicks(monitored_seasons=seasons, search_seasons=seasons)
    clean = media_requests.sanitise_title(title)
    if not clean:
        return refusal("A title is needed to ask for it.")
    result = media_requests.add_title(
        get_db(),
        kind=kind,
        tmdb_id=tmdb_id,
        seasons=picks,
        user=caller.username,
        via=_shared.via(),
        title=clean,
        secret_key=_shared.config().secret_key,
    )
    data = {"outcome": result.outcome, "kind": kind, "tmdb_id": tmdb_id, "title": clean}
    if result.ok or result.outcome == "already_there":
        return ok(result.message, data)
    return refusal(result.message)


@tool(role="any", twin="GET /api/downloads", read_only=True)
def queue(page: int = 1, per_page: int = 25) -> CallToolResult:
    """What is downloading now, with progress. Use it for "what's downloading" or "is my movie
    ready yet". An admin sees every download, each with a job_ref for cancel_download and
    retry_download, and those kept for a video nobody could place (kept), which
    cancel_download removes; anyone else sees only their own, with no job_ref."""
    caller = current_caller()
    data = jobs.queue(get_db(), _shared.config().secret_key, user=caller.username, role=caller.role)
    items: list[dict[str, Any]] = [
        {k: v for k, v in item.items() if not (k == "job_ref" and v is None)}
        for item in data["items"]  # type: ignore[attr-defined]
    ]
    chunk, next_page = page_of(items, page, per_page)
    outage = data["outage"]
    summary = plural(len(items), "download") + (f"; {outage}" if outage else "")
    return ok(
        summary,
        {
            "items": chunk,
            "total": len(items),
            "page": max(1, page),
            "next_page": next_page,
            "outage": outage or None,
        },
    )


@tool(role="any", twin="GET /api/downloads", read_only=True)
def coming_up(page: int = 1, per_page: int = 25) -> CallToolResult:
    """What is expected out soon (films and episodes not out yet), soonest first. Use it for
    "what's coming up". An admin sees all of it; anyone else only what they asked for."""
    caller = current_caller()
    rows = jobs.coming_up(
        get_db(),
        _shared.config().secret_key,
        user=caller.username,
        role=caller.role,
        today=now_utc().date(),
    )
    chunk, next_page = page_of(rows, page, per_page)
    return ok(
        f"{len(rows)} coming up",
        {"items": chunk, "total": len(rows), "page": max(1, page), "next_page": next_page},
    )


@tool(role="admin", twin="POST /api/downloads/{key}/stop", destructive=True)
def cancel_download(job_ref: str | None = None, code: str | None = None) -> CallToolResult:
    """Cancel a download that is stuck, has not started or has no_room, or remove a kept one,
    which deletes its video (admin). Two steps.
    First call with the job_ref from the queue: it returns what would be cancelled and a code.
    Show that to the user and get a clear yes in the chat; only then call again with the code
    (and no job_ref)."""
    caller = current_caller()
    conn = get_db()
    secret_key = _shared.config().secret_key
    try:
        if code is None:
            if not job_ref:
                return refusal("Say which download to cancel: call queue and pass its job_ref.")
            shown = jobs.cancel_preview(
                conn, secret_key, job_ref, user=caller.username, role=caller.role
            )
            new_code = confirm.preview(
                _CANCEL, {"job_ref": job_ref, "title": shown["title"]}, str(shown["digest"])
            )
            preview = {k: v for k, v in shown.items() if k != "digest"}
            asked = (
                f"Remove '{shown['title']}'? This deletes the video it holds."
                if shown.get("deletes_video")
                else f"Cancel '{shown['title']}'?"
            )
            return ok(
                f"{asked} Get a clear yes from the user, then call again with this code.",
                {"preview": preview, "code": new_code},
            )
        try:
            pending = confirm.confirm(_CANCEL, code)
        except ToolError as spent:
            return refusal(str(spent))
        if (limited := _shared.over_limit(_ITEM_ACTION_LIMITER)) is not None:
            return limited
        # The code is spent only once the cancel has passed every check that can refuse it.
        done = jobs.cancel(
            conn,
            secret_key,
            str(pending.payload["job_ref"]),
            user=caller.username,
            role=caller.role,
            via=_shared.via(),
            digest=pending.digest,
            before=pending.take,
        )
        title = pending.payload["title"]
    except ToolError as spent:
        return refusal(str(spent))
    except JobError as exc:
        if exc.code == "changed":
            return refusal("That download has changed since the preview. Preview it again.")
        return refusal(exc.message)
    said = f"Cancelled '{title}'."
    if "removed" in done:
        said = (
            f"Removed '{title}'."
            if done["removed"]
            else f"'{title}' is off the list, but its folder couldn’t be removed yet."
        )
    return ok(said, {"title": title, **done})


@tool(role="admin", twin="POST /api/downloads/{key}/another")
def retry_download(job_ref: str) -> CallToolResult:
    """Try a stuck download again, or resume a paused one (admin). One with no_room is replaced
    by another copy, which may be smaller. Use the job_ref from the queue."""
    caller = current_caller()
    if (limited := _shared.over_limit(_ITEM_ACTION_LIMITER)) is not None:
        return limited
    try:
        done = jobs.retry(
            get_db(),
            job_ref,
            user=caller.username,
            role=caller.role,
            via=_shared.via(),
            secret_key=_shared.config().secret_key,
        )
    except JobError as exc:
        return refusal(exc.message)
    return ok(f"Download {done['action']}.", dict(done))
