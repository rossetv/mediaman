"""Tools for the library: browse it, list it with filters, keep, delete and get a fresh copy."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import date
from typing import Annotated, Any, Literal

from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import CallToolResult
from pydantic import Field

from mediaman.domain.auth.oauth import store
from mediaman.domain.auth.reauth import reauth_window_seconds
from mediaman.domain.eviction.kept import a_keep_could_reach
from mediaman.domain.library import browse, personal
from mediaman.domain.media_actions import deletion
from mediaman.domain.media_actions import requests as media_requests
from mediaman.domain.media_actions.deletion import DeletePlan, DeleteRefused
from mediaman.domain.media_actions.keep import KeepRefused, keep_item
from mediaman.platform.db import get_db
from mediaman.shared.format import format_bytes
from mediaman.web.mcp import confirm
from mediaman.web.mcp.auth import configured_base
from mediaman.web.mcp.caller import McpCaller, current_caller
from mediaman.web.mcp.registry import ok, plural, refusal, tool
from mediaman.web.mcp.tools import _shared
from mediaman.web.middleware.rate_limit import refusal as wait_words
from mediaman.web.repository.kept import KeepRow, fetch_keep, fetch_seasons_for_show
from mediaman.web.repository.library_query import VALID_SORTS, VALID_TYPES
from mediaman.web.routes._ids import ID_MAX, TMDB_ID_MAX
from mediaman.web.routes.library_api import _KEEP_LIMITER
from mediaman.web.routes.library_api.delete import _DELETE_LIMITER
from mediaman.web.routes.users.rate_limits import _wait_text

_DELETE = "delete"
_KEEP = "keep"
_MAX_ITEMS = deletion.MAX_SEASONS + 1
_MAX_PAGE = 10_000
# A size far past any disk, so that bytes still fit the database's integers.
_MAX_GB = 1_000_000

Page = Annotated[int, Field(ge=1, le=_MAX_PAGE)]
Year = Annotated[int | None, Field(ge=0, le=9999)]
Gigabytes = Annotated[float | None, Field(ge=0, le=_MAX_GB)]


def _digest(*parts: object) -> str:
    return hashlib.sha256(json.dumps(parts, default=str).encode()).hexdigest()


def _reauth_link(caller: McpCaller) -> str:
    return f"{configured_base()}/oauth/reauth?c={caller.public_id}"


def _reauth_needed(caller: McpCaller, extra: dict[str, object]) -> CallToolResult:
    left = extra.get("allowance_left")
    needed = extra.get("titles_needed")
    if isinstance(left, int) and isinstance(needed, int) and left > 0:
        why = (
            f"That needs {plural(needed, 'title')} but only {left} more can be deleted today "
            "without your password."
        )
    else:
        why = "No more titles can be deleted today without your password."
    return refusal(
        f"{why} Re-enter your password at this link to go on, then ask again: "
        f"{_reauth_link(caller)}"
    )


def _lift_words(reauthed: bool) -> str:
    """What a recent password changes for a delete, and how long it lasts."""
    if not reauthed:
        return ""
    return (
        " The user's password was entered lately, so the daily limit is lifted for "
        f"{_wait_text(reauth_window_seconds())} after they entered it."
    )


_GONE = "A title in that preview is no longer in the library. Preview it again."


def _delete_refusal(refused: DeleteRefused) -> CallToolResult:
    if refused.error == "reauth_required":
        return _reauth_needed(current_caller(), refused.extra)
    if refused.error == "forbidden" and refused.message is None:
        return refusal(
            "No such title in the library. Use the item ids from library_list, "
            "and for a show its season ids."
        )
    text = refused.message or "That could not be deleted."
    if refused.title:
        text = f"{refused.title}: {text}"
    if refused.deleted:
        text += f" Already deleted before it stopped: {', '.join(refused.deleted)}."
    return refusal(text)


@tool(role="any", twin="GET /api/watch/library/{kind}/row", read_only=True)
def watch_library(
    q: Annotated[str, Field(max_length=200)] = "",
    kind: Literal["movie", "tv", "show"] | None = None,
    page: Page = 1,
) -> CallToolResult:
    """Browse or search what is in the library, as the Watch page shows it. Use it for "what
    movies do we have", "is Adventure Time in the library" or "show me what was added lately".
    Newest first, or best name match first when q is given; kind narrows to movie or tv.
    40 titles a page; next_page says whether there are more."""
    caller = current_caller()
    try:
        found = browse.watch_library(
            get_db(),
            _shared.config(),
            user=caller.username,
            q=q or None,
            kind=None if kind is None else "movie" if kind == "movie" else "show",
            page=page,
        )
    except browse.BrowseError as exc:
        return refusal(exc.message or "That search could not be run. Check kind and page.")
    rows: list[dict[str, Any]] = found["items"]  # type: ignore[assignment]
    items = [
        {k: _kind_word(v) if k == "kind" else v for k, v in row.items() if k != "poster_url"}
        for row in rows
    ]
    total = int(found["total"])  # type: ignore[call-overload]
    more = page * browse.LIBRARY_PAGE_SIZE < total
    return ok(
        f"{plural(total, 'title')} in the library" + (f", page {page}" if total else ""),
        {"items": items, "total": total, "page": page, "next_page": page + 1 if more else None},
    )


def _kind_word(kind: object) -> object:
    """A title's kind as every tool says it: movie, tv or anime; the Watch page's "show" is tv."""
    return "tv" if kind == "show" else kind


def _years(conn: sqlite3.Connection, ids: list[str]) -> dict[str, int | None]:
    if not ids:
        return {}
    marks = ",".join("?" * len(ids))
    rows = conn.execute(f"SELECT id, year FROM media_items WHERE id IN ({marks})", ids)
    return {row["id"]: row["year"] for row in rows}


def _seasons_of(
    conn: sqlite3.Connection, row: dict[str, Any], could_reach: set[str]
) -> list[dict[str, Any]]:
    key = row.get("show_rating_key") or row.get("show_title_raw") or ""
    return [
        {
            "item": s.id,
            "season": s.season_number,
            "size_bytes": s.file_size_bytes,
            "kept": s.kept,
        }
        for s in fetch_seasons_for_show(conn, str(key), could_reach=could_reach)
    ]


def _tv_or_anime(media_type: str) -> str:
    return "anime" if media_type.startswith("anime") else "tv"


def _day(value: str | None, name: str) -> str | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value[:10]).isoformat()
    except ValueError:
        raise ValueError(f"{name} must be a date such as 2024-01-31") from None


@tool(role="admin", twin="GET /api/library", read_only=True)
def library_list(
    q: Annotated[str, Field(max_length=200)] = "",
    kind: Literal["movie", "tv", "anime", "kept"] | None = None,
    year_from: Year = None,
    year_to: Year = None,
    min_gb: Gigabytes = None,
    max_gb: Gigabytes = None,
    added_after: str | None = None,
    added_before: str | None = None,
    sort: str = "added_desc",
    page: Page = 1,
    per_page: int = 25,
) -> CallToolResult:
    """List the library with filters, as the Library page does (admin). Use it for "clean up
    the library", "what are the biggest films" or "what did we add before 2020 that nobody
    watched". Filters: kind, year_from/year_to, min_gb/max_gb (size), added_after/added_before
    (dates such as 2024-01-31), q for words in the name. sort is one of added_desc, added_asc,
    name_asc, name_desc, size_desc, size_asc, watched_desc, watched_asc. Each title carries the
    item id that keep and delete take; for a show, item ids are those of its seasons."""
    caller = current_caller()
    if sort not in VALID_SORTS:
        return refusal(f"sort must be one of {', '.join(sorted(VALID_SORTS))}.")
    if kind is not None and kind not in VALID_TYPES:
        return refusal(f"kind must be one of {', '.join(sorted(VALID_TYPES))}.")
    try:
        after, before = _day(added_after, "added_after"), _day(added_before, "added_before")
    except ValueError as exc:
        return refusal(str(exc))
    per_page = max(1, min(per_page, 100))
    conn = get_db()
    try:
        rows, total = personal.admin_library(
            conn,
            role=caller.role,
            q=q,
            kind=kind or "",
            year_from=year_from,
            year_to=year_to,
            min_bytes=None if min_gb is None else int(min_gb * 1024**3),
            max_bytes=None if max_gb is None else int(max_gb * 1024**3),
            added_after=after,
            added_before=before,
            sort=sort,
            page=max(1, page),
            per_page=per_page,
        )
    except personal.NotAllowed:
        return refusal()
    years = _years(conn, [str(r["id"]) for r in rows])
    items: list[dict[str, Any]] = []
    could_reach = a_keep_could_reach(conn)
    for row in rows:
        item: dict[str, Any] = {
            "item": row["id"],
            "kind": "movie"
            if row["media_type"] == "movie"
            else _tv_or_anime(str(row["media_type"])),
            "title": row["show_title_raw"] if row["is_tv"] else row["title"],
            "year": years.get(str(row["id"])),
            "size_bytes": row["file_size_bytes"],
            "size": row["file_size"],
            "added": row["added_at"],
            "last_watched": row["last_watched"],
            "kept": bool(row["protected"]) or bool(row["show_kept"]),
            "keep": row["protection_label"] or None,
        }
        if row["is_tv"]:
            item["seasons"] = _seasons_of(conn, row, could_reach)
        items.append(item)
    page = max(1, page)
    more = page * per_page < total
    return ok(
        f"{plural(total, 'title')} {'matches' if total == 1 else 'match'}"
        + (f", page {page}" if total else ""),
        {"items": items, "total": total, "page": page, "next_page": page + 1 if more else None},
    )


def _title_of(conn: sqlite3.Connection, item: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT title, show_title, year, media_type, season_number FROM media_items WHERE id = ?",
        (item,),
    ).fetchone()
    if row is None:
        return None
    is_season = row["media_type"] != "movie"
    shown: dict[str, Any] = {
        "item": item,
        "kind": _tv_or_anime(str(row["media_type"])) if is_season else "movie",
        "title": (row["show_title"] if is_season and row["show_title"] else row["title"]),
        "year": row["year"],
    }
    if is_season and row["season_number"] is not None:
        shown["season"] = row["season_number"]
    return shown


def _keep_state(item: str, current: KeepRow | None) -> str:
    return _digest(item, current.action, current.execute_at) if current else _digest(item, None)


@tool(role="admin", twin="POST /api/media/{media_id}/keep")
def keep(
    item: Annotated[str, Field(min_length=1, max_length=128)],
    duration: Literal["7 days", "30 days", "90 days", "forever"],
    code: Annotated[str | None, Field(max_length=64)] = None,
) -> CallToolResult:
    """Keep a title so it is never cleaned up, for 7 days, 30 days, 90 days or forever (admin).
    Use it for "keep this" or "don't delete that". item is the id from library_list. Keeping for
    7, 30 or 90 days happens at once, unless it would end a keep forever. Keeping forever, or
    ending a keep forever, takes two calls: the first returns a preview and a code; show it to
    the user, get a clear yes in the chat, then call again with the same item and duration and
    that code."""
    caller = current_caller()
    conn = get_db()
    shown = _title_of(conn, item)
    if shown is None:
        if code is not None:
            return refusal(_GONE)
        return refusal("No such title in the library. Use an item id from library_list.")
    name = f"{shown['title']}" + (f" season {shown['season']}" if "season" in shown else "")
    until = "forever" if duration == "forever" else f"for {duration}"
    read = fetch_keep(conn, item)
    shortens = duration != "forever" and read is not None and read.action == "protected_forever"
    try:
        if duration == "forever" or shortens:
            state = _keep_state(item, read)
            if code is None:
                new_code = confirm.preview(
                    _KEEP, {"item": item, "duration": duration}, state, conn=conn
                )
                question = (
                    f"Keep {name} {until}, ending its keep forever?"
                    if shortens
                    else f"Keep {name} forever?"
                )
                return ok(
                    f"{question} Get a clear yes from the user, then call again with this code.",
                    {"preview": shown, "duration": duration, "code": new_code},
                )
            try:
                pending = confirm.confirm(_KEEP, code, conn=conn)
            except ToolError as spent:
                return refusal(str(spent))
            if pending.payload.get("item") != item or pending.payload.get("duration") != duration:
                return refusal("That code is for another keep. Preview this one again.")
            if pending.digest != state:
                return refusal("That title has changed since the preview. Preview it again.")
            if (limited := _shared.over_limit(_KEEP_LIMITER)) is not None:
                return limited
            try:
                pending.take()
            except ToolError as spent:
                return refusal(str(spent))
        elif (limited := _shared.over_limit(_KEEP_LIMITER)) is not None:
            return limited
        done = keep_item(
            conn,
            item,
            duration,
            user=caller.username,
            role=caller.role,
            via=_shared.via(),
            guarded=True,
            read=read,
        )
    except KeepRefused as refused:
        return refusal(refused.message)
    note = (
        " It was already being deleted, so its files may be gone." if done.deletion_running else ""
    )
    return ok(
        f"Kept {name} {until}.{note}",
        {"item": shown, "duration": duration, "ends": done.execute_at},
    )


_NAMED_MAX = 10


def _seasons_text(seasons: list[int]) -> str:
    """Seasons as a person reads them: 1-3, 5."""
    runs: list[list[int]] = []
    for number in sorted(seasons):
        if runs and number == runs[-1][-1] + 1:
            runs[-1].append(number)
        else:
            runs.append([number])
    parts = [
        f"{run[0]}-{run[-1]}" if len(run) > 2 else ", ".join(str(n) for n in run) for run in runs
    ]
    return ("season " if len(seasons) == 1 else "seasons ") + ", ".join(parts)


def _named(title: dict[str, Any]) -> str:
    """A title as the preview names it: a film with its year, a show with the seasons that go."""
    year = f"{title['year']}" if title.get("year") else ""
    if title["kind"] != "tv":
        return f"{title['name']} ({year})" if year else str(title["name"])
    seasons = title["seasons"]
    inside = ", ".join(part for part in (year, _seasons_text(seasons) if seasons else "") if part)
    return f"{title['name']} ({inside})" if inside else str(title["name"])


def _names(titles: list[dict[str, Any]]) -> str:
    """Up to ten titles by name, then how many more."""
    named = [_named(t) for t in titles[:_NAMED_MAX]]
    if len(titles) > _NAMED_MAX:
        named.append(f"and {len(titles) - _NAMED_MAX} more")
        return ", ".join(named)
    return ", ".join(named[:-1]) + f" and {named[-1]}" if len(named) > 1 else named[0]


def _delete_preview(
    conn: sqlite3.Connection, caller: McpCaller, ids: list[str], reauthed: bool
) -> deletion.DeletePreview:
    return deletion.delete_preview(
        conn,
        ids,
        [],
        user=caller.username,
        role=caller.role,
        reauthed=reauthed,
        secret_key=_shared.config().secret_key,
        per_user=True,
        batch=True,
    )


@tool(role="admin", twin="POST /api/media/{media_id}/delete", destructive=True)
def delete(
    items: Annotated[list[str] | None, Field(max_length=_MAX_ITEMS)] = None,
    even_if_playing: bool = False,
    code: Annotated[str | None, Field(max_length=64)] = None,
) -> CallToolResult:
    """Delete titles from the library and free their space (admin). Use it for "delete this",
    "clean up the library" or "get rid of those". Takes two calls. First call with items, the
    item ids from library_list (a movie's id, or the ids of the seasons of a show to delete): it
    deletes nothing and returns exactly what would go, the space freed and a code. Show that to
    the user and get a clear yes in the chat, then call again with only that code. A kept title
    is never deleted. A title playing now is deleted only if the user says so: preview again with
    even_if_playing true. Past 3 titles a day the user must re-enter their password at a link
    this tool gives."""
    caller = current_caller()
    conn = get_db()
    try:
        if code is None:
            return _preview_delete(conn, caller, items or [], even_if_playing)
        return _confirm_delete(conn, caller, code)
    except DeleteRefused as refused:
        return _delete_refusal(refused)


def _preview_delete(
    conn: sqlite3.Connection, caller: McpCaller, items: list[str], even_if_playing: bool
) -> CallToolResult:
    if not items:
        return refusal("Say which titles to delete: item ids from library_list.")
    ids = list(dict.fromkeys(items))
    per_minute = deletion._DELETE_LIMITER.max_attempts
    # The limiter counts titles, and a show's seasons are one.
    if len(deletion._title_groups(conn, ids)) > per_minute:
        return refusal(
            f"Delete at most {per_minute} titles at a time; split the rest into another go."
        )
    reauthed = store.reauth_open(conn, caller.user_id, caller.public_id)
    preview = _delete_preview(conn, caller, ids, reauthed)
    data: dict[str, Any] = {
        "items": list(preview.ids),
        "titles": preview.titles,
        "space_freed_bytes": preview.bytes_freed,
        "space_freed": format_bytes(preview.bytes_freed),
        "kept": preview.kept,
        "playing_now": preview.playing_now,
        "plex_unreadable": preview.plex_unreadable,
        "deletion_running": preview.deletion_running,
        # A recent password lifts the daily count, whatever the count says.
        "deletes_left_today": None if reauthed else preview.allowance_left,
        "daily_limit_lifted": reauthed,
    }
    one = len(preview.titles) == 1
    if preview.kept:
        return ok(
            f"Not deleted: {'it is' if one else 'a title here is'} kept. Remove its keep first.",
            data,
        )
    if preview.deletion_running:
        return ok(
            "Not deleted: it is already being deleted."
            if one
            else "Not deleted: one of these is already being deleted.",
            data,
        )
    if (preview.playing_now or preview.plex_unreadable) and not even_if_playing:
        why = "is playing now" if preview.playing_now else "may be playing (Plex could not say)"
        return ok(
            f"{'It' if one else 'A title here'} {why}. Ask the user whether to delete it anyway, then preview "
            "again with even_if_playing true.",
            data,
        )
    new_code = confirm.preview(
        _DELETE,
        {
            "ids": list(preview.ids),
            # A yes covers the titles that were playing when it was given, or all of them when
            # Plex could not say, and nothing that starts playing after.
            "yes_for": list(preview.ids if preview.plex_unreadable else preview.playing)
            if even_if_playing
            else [],
            "yes_unreadable": even_if_playing and preview.plex_unreadable,
        },
        preview.digest,
        conn=conn,
    )
    frees = (
        ". Hardlinked: removing it frees no space. Delete anyway?"
        if preview.hardlinked
        else f", freeing {format_bytes(preview.bytes_freed)}?"
    )
    return ok(
        f"Delete {_names(preview.titles)}{frees} Get a clear yes from the user, then call again "
        "with this code." + _lift_words(reauthed),
        {**data, "code": new_code},
    )


def _confirm_delete(conn: sqlite3.Connection, caller: McpCaller, code: str) -> CallToolResult:
    try:
        pending = confirm.confirm(_DELETE, code, conn=conn)
    except ToolError as spent:
        return refusal(str(spent))
    ids = [str(each) for each in pending.payload["ids"]]
    reauthed = store.reauth_open(conn, caller.user_id, caller.public_id)
    # A refusal here, for a password, a changed state or a limit, leaves the code unspent.
    try:
        again = _delete_preview(conn, caller, ids, reauthed)
    except DeleteRefused as refused:
        if refused.error == "forbidden" and refused.message is None:
            return refusal(_GONE)
        raise
    if again.digest != pending.digest:
        return refusal("That has changed since the preview. Preview it again.")
    yes_for = {str(each) for each in pending.payload.get("yes_for", [])}
    yes_unreadable = bool(pending.payload.get("yes_unreadable"))
    if newly := [title for each, title in again.playing.items() if each not in yes_for]:
        return refusal(
            f"{newly[0]} is playing now, and the yes was not for it. Ask the user whether to "
            "delete it anyway, then preview again with even_if_playing true."
        )
    if again.plex_unreadable and not yes_unreadable:
        return refusal(
            "Plex could not say whether a title here is playing. Ask the user whether to delete "
            "it anyway, then preview again with even_if_playing true."
        )
    if _DELETE_LIMITER.remaining(caller.username) < len(again.titles):
        return refusal(wait_words(_DELETE_LIMITER, caller.username))
    try:
        result = deletion.delete_confirm(
            conn,
            DeletePlan(ids=tuple(ids), digest=pending.digest),
            user=caller.username,
            role=caller.role,
            via=_shared.via(),
            reauthed=reauthed,
            even_if_playing=bool(yes_for) or yes_unreadable,
            secret_key=_shared.config().secret_key,
            per_user=True,
            batch=True,
            before=pending.take,
        )
    except ToolError as spent:
        return refusal(str(spent))
    return ok(result.message, {"deleted": result.ids})


@tool(role="any", twin="POST /api/media/redownload")
def fresh_copy(
    title: Annotated[str, Field(min_length=1, max_length=256)],
    tmdb_id: Annotated[int | None, Field(ge=1, le=TMDB_ID_MAX)] = None,
    tvdb_id: Annotated[int | None, Field(ge=1, le=ID_MAX)] = None,
    season_number: Annotated[int | None, Field(ge=0, le=10000)] = None,
) -> CallToolResult:
    """Get a fresh copy of a title that was removed, downloading it again. Use it for "bring
    back that film" or "get that season again". A movie takes its tmdb_id; a season takes the
    show's tvdb_id and the season_number. An admin may do this for anything removed; anyone else
    only for a film that was taken out to make room. The file there now stays until the new one
    is in."""
    caller = current_caller()
    result = media_requests.redownload(
        get_db(),
        media_requests.ItemRef(
            title=title, tmdb_id=tmdb_id, tvdb_id=tvdb_id, season_number=season_number
        ),
        user=caller.username,
        role=caller.role,
        via=_shared.via(),
        secret_key=_shared.config().secret_key,
    )
    if result.ok:
        return ok(result.message, {"title": title, "tmdb_id": tmdb_id, "tvdb_id": tvdb_id})
    return refusal(result.message)
