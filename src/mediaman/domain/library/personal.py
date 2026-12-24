"""What a person may read of their own: their taste portrait, ratings and seen list, their picks,
their watch history (everyone's, for an admin), and, for an admin, the whole library list.

These take a connection and plain arguments, never a request. A person's taste, ratings, seen
list and picks are only ever their own: no argument names anyone else's.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, replace
from datetime import date
from typing import Literal

from mediaman.domain.ai.picks.styles import Choice, read_choices
from mediaman.domain.ai.picks.taste_portrait import Lane, Offer, Stored, read_portrait, taken_in
from mediaman.domain.library.scanner.repository.audit import AuditRow
from mediaman.shared.format import format_day_month
from mediaman.shared.time import parse_iso_strict_utc
from mediaman.web.repository import history as repo
from mediaman.web.repository.library_query import fetch_library
from mediaman.web.repository.ratings import levels_for
from mediaman.web.repository.recommended import fetch_recommendations, group_into_batches
from mediaman.web.repository.search_assist import user_id_of
from mediaman.web.repository.seen_titles import PersonMarks, person_marks

HistoryScope = Literal["own", "everyone"]


class NotAllowed(Exception):
    """The person's role does not let them read this."""


def _style(
    style: Lane | Offer, choices: dict[str, Choice], taken: set[str], shares: dict[str, int] | None
) -> dict[str, object]:
    found = {a.title.casefold(): a for a in style.found}
    shown: dict[str, object] = {"key": style.key, "name": style.name}
    if isinstance(style, Lane):
        shown |= {
            "share": style.share,
            "loves": style.loves,
            "was_share": shares.get(style.key) if shares else None,
            # Only a lane that a portrait before this one did not have.
            "new": shares is not None and style.key not in shares,
        }
    chosen = choices.get(style.key)
    shown["choice"] = chosen.choice if chosen else 0
    shown["taken"] = style.key in taken
    shown["anchors"] = [
        found[t.casefold()].shown() if t.casefold() in found else {"title": t, "poster": None}
        for t in style.anchors
    ]
    return shown


def portrait_shown(
    conn: sqlite3.Connection, username: str, stored: Stored
) -> dict[str, object] | None:
    """*stored*, *username*'s portrait, as data; None when none has been made."""
    portrait = stored.portrait
    if portrait is None or not stored.made_at:
        return None
    user_id = user_id_of(conn, username)
    choices = {c.key: c for c in read_choices(conn, user_id)} if user_id is not None else {}
    taken = taken_in(stored, choices)
    made = parse_iso_strict_utc(stored.made_at)
    return {
        "made_at": stored.made_at,
        "made_by": stored.made_by,
        "made": format_day_month(made, long_month=True) if made else "",
        "summary": portrait.summary,
        "lanes": [_style(lane, choices, taken, stored.prev_shares) for lane in portrait.lanes],
        "offers": [_style(offer, choices, taken, None) for offer in portrait.offers],
        "avoid": list(portrait.avoid),
        "stretch": {"note": portrait.stretch, "appetite": portrait.appetite},
    }


def _names(
    conn: sqlite3.Connection, user_id: int | None
) -> dict[tuple[str, int], tuple[object, object]]:
    """The title and year stored with each of a person's ratings and marks, by type and TMDB id."""
    if user_id is None:
        return {}
    rows = conn.execute(
        "SELECT media_type, tmdb_id, title, year FROM user_seen_titles WHERE user_id = :id"
        " UNION ALL SELECT media_type, tmdb_id, title, year FROM user_ratings WHERE user_id = :id",
        {"id": user_id},
    )
    return {(r["media_type"], r["tmdb_id"]): (r["title"], r["year"]) for r in rows if r["title"]}


def taste(conn: sqlite3.Connection, username: str) -> dict[str, object]:
    """*username*'s own taste portrait, ratings and seen list."""
    stored = read_portrait(conn, username)
    user_id = user_id_of(conn, username)
    levels = levels_for(conn, user_id) if user_id is not None else {}
    marks = person_marks(conn, username)
    names = _names(conn, user_id)

    def named(kind: str, tmdb_id: int) -> dict[str, object]:
        found = names.get((kind, tmdb_id))
        shown: dict[str, object] = {"media_type": kind, "tmdb_id": tmdb_id}
        return shown | {"title": found[0], "year": found[1]} if found else shown

    return {
        "portrait": portrait_shown(conn, username, stored),
        "note": stored.note,
        "ratings": [
            {**named(kind, tmdb_id), "level": level} for (kind, tmdb_id), level in levels.items()
        ],
        "seen": [
            {
                **named(kind, tmdb_id),
                "through_season": through,
                "partly": (kind, tmdb_id) in marks.partly,
            }
            for (kind, tmdb_id), through in marks.seen.items()
        ],
    }


def recommendations(
    conn: sqlite3.Connection, username: str, marks: PersonMarks | None = None
) -> list[dict[str, object]]:
    """*username*'s own picks in batches, newest first, less what they rated a strong no or
    marked watched. *marks*: their ratings and marks when the caller has read them already."""
    own = marks or person_marks(conn, username)
    return group_into_batches(
        fetch_recommendations(conn, username), date.today(), own.levels, own.seen
    )


@dataclass(frozen=True, slots=True)
class Listing:
    """A numbered page of history: 1-based, or past the last one and empty."""

    page: int
    total: int
    entries: list[repo.Entry]
    next_cursor: str | None
    #: The event asked for, when it is on this page.
    open_id: int | None = None


def pages(total: int, per_page: int) -> int:
    return max(1, (total + per_page - 1) // per_page)


def read_page(
    conn: sqlite3.Connection, viewer: repo.Viewer, filters: repo.Filters, page: int, per_page: int
) -> Listing:
    came = repo.read_outcomes(conn, viewer, filters)
    found = repo.history_page(conn, viewer, filters, per_page=per_page, came=came)
    total = found.total or 0
    if page == 1:
        return Listing(1, total, found.entries, found.next_cursor)
    cursor = found.next_cursor if page <= pages(total, per_page) else None
    skip = (page - 2) * per_page
    while cursor and skip:
        step = min(skip, repo.PER_PAGE_MAX)
        cursor = repo.history_page(
            conn, viewer, filters, cursor=cursor, per_page=step, came=came
        ).next_cursor
        skip -= step
    if cursor is None:
        return Listing(page, total, [], None)
    found = repo.history_page(conn, viewer, filters, cursor=cursor, per_page=per_page, came=came)
    return Listing(page, total, found.entries, found.next_cursor)


def _page_of_event(
    conn: sqlite3.Connection,
    viewer: repo.Viewer,
    filters: repo.Filters,
    event_id: int,
    per_page: int,
) -> int | None:
    """The page that holds *event_id*; None when *viewer* may not see it or a filter hides it."""
    event = repo.event_for(conn, viewer, event_id)
    if event is None:
        return None
    since = repo.parse_filters(since=event.created_at).since
    if since is None:
        return None
    from_then = replace(filters, since=since)
    came = repo.read_outcomes(conn, viewer, from_then)
    before = repo.history_page(conn, viewer, from_then, per_page=1, came=came).total or 0
    # Less what shares the event's moment and is listed from it on.
    cursor: str | None = repo.cursor_of(event)
    while cursor:
        rest = repo.history_page(
            conn, viewer, from_then, cursor=cursor, per_page=repo.PER_PAGE_MAX, came=came
        )
        before -= len(rest.entries)
        cursor = rest.next_cursor
    return before // per_page + 1


def history(
    conn: sqlite3.Connection,
    viewer: repo.Viewer,
    *,
    page: int = 1,
    scope: HistoryScope = "own",
    per_page: int = 25,
    filters: repo.Filters | None = None,
    event: str = "",
) -> Listing:
    """A page of what *viewer* did, newest first; with scope "everyone", of everyone: an admin's
    only. A page past the last reads the last.

    *filters*: the caller's own, in place of the scope's; the role check holds with them, and
    the repository shows a non-admin only their own rows whatever the filters say. *event*: an
    event's id, to read the page that holds it when there is one."""
    page = max(1, page)
    per_page = max(1, min(per_page, repo.PER_PAGE_MAX))
    if scope == "everyone" and not viewer.is_admin:
        raise NotAllowed("only an admin may read everyone's history")
    if filters is None:
        filters = repo.Filters()
        if scope == "own":
            filters = replace(filters, user=repo.Who("account", viewer.username).value)
    event_id = int(event) if event.isdecimal() and len(event) < 19 else None
    held = event_id and _page_of_event(conn, viewer, filters, event_id, per_page)
    if held:
        listing = read_page(conn, viewer, filters, held, per_page)
        if any(isinstance(e, AuditRow) and e.id == event_id for e in listing.entries):
            return replace(listing, open_id=event_id)
    listing = read_page(conn, viewer, filters, page, per_page)
    last = pages(listing.total, per_page)
    return read_page(conn, viewer, filters, last, per_page) if listing.page > last else listing


def admin_library(
    conn: sqlite3.Connection,
    *,
    role: str,
    q: str = "",
    kind: str = "",
    year_from: int | None = None,
    year_to: int | None = None,
    min_bytes: int | None = None,
    max_bytes: int | None = None,
    added_after: str | None = None,
    added_before: str | None = None,
    sort: str = "added_desc",
    page: int = 1,
    per_page: int = 20,
) -> tuple[list[dict[str, object]], int]:
    """A page of the library as its page shows it, and how many items match; an admin's only."""
    if role != "admin":
        raise NotAllowed("only an admin may read the library")
    page = max(1, page)
    per_page = max(1, min(per_page, 100))
    return fetch_library(
        conn,
        q=q,
        media_type=kind,
        sort=sort,
        page=page,
        per_page=per_page,
        year_from=year_from,
        year_to=year_to,
        min_bytes=min_bytes,
        max_bytes=max_bytes,
        added_after=added_after,
        added_before=added_before,
    )
