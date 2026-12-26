"""Tools for finding titles: search, what is new and popular, one title's details, the
caller's own taste and picks, and their watch history."""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Callable, Iterable, Mapping
from typing import Annotated, Any, Literal

from mcp_types import CallToolResult
from pydantic import Field

from mediaman.domain.library import browse, personal
from mediaman.domain.library.scanner.repository.audit import AuditRow
from mediaman.platform.db import get_db
from mediaman.shared.deleted_media import fetch_deleted_media
from mediaman.web.history_text import redact_text, scrub_control
from mediaman.web.mcp.caller import current_caller
from mediaman.web.mcp.outside_text import MAX_NAME, as_name
from mediaman.web.mcp.registry import DEFAULT_PAGE_SIZE, ok, page_of, plural, refusal, tool
from mediaman.web.mcp.tools import _shared
from mediaman.web.repository import history as repo
from mediaman.web.repository import seen_titles
from mediaman.web.repository import watch_library as lib
from mediaman.web.repository.activity import Outcome
from mediaman.web.routes._history_view import shown_name, split_security_body
from mediaman.web.routes.history import _build_item

Page = Annotated[int, Field(ge=1, description="Page number, from 1.")]
PerPage = Annotated[int, Field(ge=1, le=100, description="Titles per page.")]

_BROWSE_REFUSALS: dict[str, str] = {
    "too_many_requests": "Too many lookups just now. Wait a minute and try again.",
    "tmdb_not_configured": "Title lookup is not set up on this server, so it cannot search.",
    "tmdb_request_failed": "The title lookup service did not answer. Try again shortly.",
    "not_found": "That title was not found.",
    "bad_kind": "kind must be 'movie' or 'tv'.",
    "bad_request": "That request was not valid.",
}


def _browse_refusal(exc: browse.BrowseError) -> CallToolResult:
    return refusal(exc.message or _BROWSE_REFUSALS.get(exc.code, "The lookup failed."))


class _Held:
    """The library's own key for a title it holds, by TMDB kind and id."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        self._libraries = lib.scanned_library_ids(conn)

    def key(self, kind: object, tmdb_id: object) -> str | None:
        if kind not in ("movie", "tv") or not isinstance(tmdb_id, int):
            return None
        refs = seen_titles.library_refs(self._conn, self._libraries, (str(kind), tmdb_id))
        return refs[0].partition("-")[2] if refs else None


def _title(held: _Held, row: Mapping[str, object], **extra: object) -> dict[str, object]:
    """A title as every tool names it: kind, TMDB id, name and year, plus its library key."""
    kind = row.get("kind") or row.get("media_type")
    shown: dict[str, object] = {
        "kind": kind,
        "tmdb_id": row.get("tmdb_id"),
        "title": row.get("title"),
        "year": row.get("year"),
    }
    if key := held.key(kind, row.get("tmdb_id")):
        shown["library_item"] = key
    return shown | {k: v for k, v in extra.items() if v is not None}


def _paged[T](
    summary: str,
    rows: list[T],
    page: int,
    per_page: int,
    shown: Callable[[T], dict[str, object]],
    **more: object,
) -> CallToolResult:
    """One page of *rows*, each turned into a title by *shown* only once it is on the page."""
    chunk, next_page = page_of(rows, page, per_page)
    return ok(
        f"{summary}: {len(rows)} found, showing {len(chunk)} on page {page}.",
        {
            "items": [shown(row) for row in chunk],
            "total": len(rows),
            "page": page,
            "next_page": next_page,
            **more,
        },
    )


@tool(role="any", twin="GET /search", read_only=True)
def search(query: str, page: Page = 1, per_page: PerPage = DEFAULT_PAGE_SIZE) -> CallToolResult:
    """Find movies and TV shows by title or words, such as "that space movie with the robot".
    Each result says whether it is in the library, requested or downloading."""
    caller = current_caller()
    conn = get_db()
    try:
        rows = browse.search(conn, _shared.config(), query, user=caller.username)
    except browse.BrowseError as exc:
        return _browse_refusal(exc)
    held = _Held(conn)
    return _paged(
        f"Search for {query!r}",
        rows,
        page,
        per_page,
        lambda r: _title(held, r, state=r.get("download_state"), rating=r.get("rating")),
    )


@tool(role="any", twin="GET /search", read_only=True)
def discover(page: Page = 1, per_page: PerPage = DEFAULT_PAGE_SIZE) -> CallToolResult:
    """What is new and popular right now: trending, popular movies and popular TV, for when
    someone asks what to watch or download."""
    caller = current_caller()
    conn = get_db()
    try:
        shelves = browse.discover(conn, _shared.config(), user=caller.username)
    except browse.BrowseError as exc:
        return _browse_refusal(exc)
    held = _Held(conn)
    rows = [(shelf, r) for shelf, shelf_rows in shelves.items() for r in shelf_rows]
    return _paged(
        "New and popular",
        rows,
        page,
        per_page,
        lambda row: _title(
            held,
            row[1],
            shelf=row[0],
            state=row[1].get("download_state"),
            rating=row[1].get("rating"),
        ),
    )


@tool(role="any", twin="GET /search", read_only=True)
def title_detail(
    kind: Literal["movie", "tv"], tmdb_id: Annotated[int, Field(ge=1)]
) -> CallToolResult:
    """Everything about one title: summary, cast, ratings, seasons and whether it is in the
    library. Use the kind and tmdb_id from a search or discover result."""
    caller = current_caller()
    conn = get_db()
    try:
        card = browse.title_detail(conn, _shared.config(), kind, tmdb_id, user=caller.username)
    except browse.BrowseError as exc:
        return _browse_refusal(exc)
    cast = card.get("cast")
    keep = (
        "tagline",
        "description",
        "runtime",
        "genres",
        "director",
        "rating_tmdb",
        "rating_imdb",
        "rating_rt",
        "rating_metascore",
        "seasons",
    )
    data = _title(_Held(conn), card, state=card.get("download_state"))
    data |= {k: card[k] for k in keep if card.get(k) is not None}
    if card.get("show_tracked") is not None:
        data["show_tracked"] = card["show_tracked"]
    if isinstance(cast, list):
        data["cast"] = cast[:10]
    return ok(f"{as_name(data['title'])} ({data['year']}), {kind}.", data)


@tool(role="any", twin="GET /api/account/taste/portrait", read_only=True)
def my_taste() -> CallToolResult:
    """Your own taste: the portrait of what you like, the titles you rated and the ones you
    marked watched. Only ever yours."""
    caller = current_caller()
    found = personal.taste(get_db(), caller.username)
    portrait = found["portrait"]
    shown: dict[str, object] | None = None
    if isinstance(portrait, dict):
        shown = {
            "summary": portrait["summary"],
            "lanes": [
                {"name": s["name"], "share": s["share"], "loves": s["loves"]}
                for s in portrait["lanes"]
            ],
            "offers": [s["name"] for s in portrait["offers"]],
            "avoid": portrait["avoid"],
            "stretch": portrait["stretch"],
        }
    data = {
        "portrait": shown,
        "note": found["note"],
        "ratings": found["ratings"],
        "seen": found["seen"],
    }
    return ok(
        f"Your taste: {plural(len(found['ratings']), 'rating')}, {len(found['seen'])} watched.",  # type: ignore[arg-type]
        data,
    )


@tool(role="any", twin="GET /api/watch/recommended", read_only=True)
def my_recommendations(page: Page = 1, per_page: PerPage = DEFAULT_PAGE_SIZE) -> CallToolResult:
    """Picks chosen for you, newest first, leaving out what you rated down or marked watched."""
    conn = get_db()
    held = _Held(conn)
    batches = personal.recommendations(conn, current_caller().username)
    picks = [(b["id"], p) for b in batches for p in _picks(b["items"])]
    return _paged(
        "Your picks",
        picks,
        page,
        per_page,
        lambda pick: _title(held, pick[1], reason=pick[1].get("reason"), batch=pick[0]),
    )


def _picks(items: object) -> Iterable[Mapping[str, object]]:
    return items if isinstance(items, list) else []


_EVENT_WORDS = {
    "re_downloaded": "downloaded again",
    "scheduled": "scheduled for deletion",
    "scheduled_deletion": "scheduled for deletion",
}
_KEEP_ACTIONS = ("snoozed", "protected", "protected_forever", "kept")


def _lowered(words: str) -> str:
    """*words* as a phrase in a sentence: its first letter lower case unless it is an acronym."""
    return words if words[1:2].isupper() else words[:1].lower() + words[1:]


def _tv_play(entry: AuditRow) -> dict[str, str]:
    """The title, TV, episode and client of a play started through Claude, as its stored text says them."""
    _, _, rest = split_security_body(scrub_control(entry.detail), entry.actor)
    try:
        body = json.loads(rest)
    except ValueError:
        return {}
    if not isinstance(body, dict):
        return {}
    found = {
        shown: redact_text(body[stored])
        for shown, stored in (("title", "title"), ("tv", "device"), ("episode", "episode"))
        if isinstance(body.get(stored), str)
    }
    if isinstance(body.get("via"), str) and (client := _client(body["via"])):
        found["via"] = client
    return found


_VIA_CLAUDE = re.compile(r" via Claude \((.*)\)(?= \[|$)")


def _client(text: str) -> str | None:
    """The client's display name in a stored ``via Claude (<name>)`` tag, which may hold parentheses itself."""
    found = _VIA_CLAUDE.search(f" {scrub_control(text)}")
    return redact_text(found.group(1)) if found else None


def _via(entry: AuditRow) -> dict[str, object]:
    """The client an event was done through, as its stored text names it, when it says so."""
    client = _client(entry.detail or "")
    return {"via": client} if client else {}


def _event_words(entry: AuditRow, seasons: dict[int, int | None]) -> dict[str, object]:
    """What an event says, as the History page says it: in words, naming its title."""
    action = entry.action
    if action == "sec:mcp.play":
        return {"what": "played on a TV", **_tv_play(entry)}
    item = _build_item(entry)
    if action.startswith("sec:"):
        return {"what": _lowered(str(item["title"]))}
    shown: dict[str, object] = {}
    if item["line_title"] != "Unknown":
        shown["title"] = item["line_title"]
    if seasons.get(entry.id) is not None:
        shown["season"] = seasons[entry.id]
        if action == "deleted":
            shown["title"] = str(item["line_title"]).rpartition(" · ")[0] or item["line_title"]
    shown |= _via(entry)
    if action in _KEEP_ACTIONS:
        how = str(item["summary"])
        return {"what": _lowered(how) or "kept"} | shown
    words = _EVENT_WORDS.get(action) or _lowered(str(item["action_label"]).replace("_", " "))
    return {"what": words} | shown


def _history_line(
    entry: repo.Entry, who: repo.Who | None, seasons: dict[int, int | None]
) -> dict[str, object]:
    line: dict[str, object]
    if isinstance(entry, repo.Play):
        line = {
            "type": "play",
            "kind": entry.media_type,
            "title": entry.title,
            "year": entry.year,
            "when": entry.started_at,
            "finished": entry.finished,
            "parts": len(entry.parts),
        }
    elif isinstance(entry, Outcome):
        # The title gives way, or the cut to a name's length takes the words after it.
        room = MAX_NAME - len(entry.before) - len(entry.after) - 2
        title = entry.title if len(entry.title) <= room else f"{entry.title[: room - 1].rstrip()}…"
        line = {
            "type": "event",
            "what": f"{entry.before} {title} {entry.after}".strip(),
            "title": entry.title,
            "when": entry.created_at,
        }
        if entry.part:
            line["part"] = entry.part
    else:
        line = {"type": "event", **_event_words(entry, seasons), "when": entry.created_at}
    return line | {"user": shown_name(who)} if who else line


@tool(role="any", twin="GET /api/history", read_only=True)
def history(
    page: Page = 1,
    per_page: PerPage = DEFAULT_PAGE_SIZE,
    everyone: Annotated[
        bool, Field(description="Admins only: everyone's history, not just yours.")
    ] = False,
) -> CallToolResult:
    """What you watched and did lately, newest first. An admin can ask for everyone's."""
    caller = current_caller()
    conn = get_db()
    viewer = repo.viewer_for(conn, caller.username)
    if viewer is None:
        return refusal()
    try:
        listing = personal.history(
            conn,
            viewer,
            page=page,
            per_page=per_page,
            scope="everyone" if everyone else "own",
        )
    except personal.NotAllowed:
        return refusal("Only an admin can read everyone's history. Ask for your own instead.")
    whose = repo.whose(conn, listing.entries) if everyone else {}
    deleted = fetch_deleted_media(conn, [e.id for e in listing.entries if isinstance(e, AuditRow)])
    seasons = {each: found.season_number for each, found in deleted.items()}
    items = [
        _history_line(e, whose.get(e.id if isinstance(e, AuditRow) else e.ref), seasons)
        for e in listing.entries
    ]
    last = personal.pages(listing.total, per_page)
    data: dict[str, Any] = {
        "items": items,
        "total": listing.total,
        "page": listing.page,
        "next_page": listing.page + 1 if listing.page < last else None,
    }
    scope = "Everyone's history" if everyone else "Your history"
    return ok(
        f"{scope}: {plural(listing.total, 'entry', 'entries')}, page {listing.page} of {last}.",
        data,
    )
