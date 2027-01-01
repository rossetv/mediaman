"""What stands above on the home page, so that no title stands twice as it opens: Up next, then
You asked for, then New in the library, then Watch next, each leaving out what the rows before it
show. The page, New in the library's later pages and Watch next all go by this."""

from __future__ import annotations

import sqlite3
from collections.abc import Collection, Sequence
from datetime import datetime
from typing import Any

from mediaman.domain.library import catalog
from mediaman.web.repository import asked
from mediaman.web.repository import watch_library as lib
from mediaman.web.repository.watch_progress import continue_watching
from mediaman.web.routes.watch.asked_api import _Row
from mediaman.web.routes.watch.catalog_api import held_fields
from mediaman.web.routes.watch.pages import _finds_next, gone_quiet, recently_added

#: The titles "Just added" at the lead's foot, where nothing is in progress.
DOCK_ADDED = 10
#: The cards You asked for shows, the rest being in its grid; as asked.js has it.
ASKED_SHOWN = 20


def ref_of(title: lib.LibraryMovie | lib.LibraryShow) -> str:
    return f"{'movie' if isinstance(title, lib.LibraryMovie) else 'show'}-{title.key}"


def in_progress(
    conn: sqlite3.Connection, username: str, libraries: list[str], now: datetime
) -> list[str]:
    """The refs of the titles in Up next, as far as the database tells: Plex is not asked, so
    one whose episode has gone from it is still among them. None are cut, since Up next takes its
    fill from those Plex still has."""
    movies = {m.key for m in lib.library_movies(conn, libraries)}
    shows = {s.key for s in lib.library_shows(conn, libraries)}
    seen = lib.show_seen(conn, username, libraries)
    refs: list[str] = []
    for entry in continue_watching(conn, username):
        progress = entry.progress
        finds_next = _finds_next(entry)
        if gone_quiet(progress, now, finds_next=finds_next):
            continue
        show = progress.show_rating_key
        if show is None:
            if progress.rating_key in movies:
                refs.append(f"movie-{progress.rating_key}")
        elif show in shows and not (finds_next and show in seen and seen[show].watched):
            refs.append(f"show-{show}")
    return refs


def up_next(
    continuing: Collection[str], recent: Sequence[lib.LibraryMovie | lib.LibraryShow]
) -> frozenset[str]:
    """The refs at the lead's foot: those *continuing*, or with none the newest of *recent*."""
    return frozenset(continuing or (ref_of(t) for t in recent[:DOCK_ADDED]))


def just_added(
    conn: sqlite3.Connection,
    username: str,
    libraries: list[str],
    index: catalog.LibraryIndex,
    now: datetime,
) -> set[str]:
    """The refs at the lead's foot where they are there for having just arrived, none being in
    progress."""
    if in_progress(conn, username, libraries, now):
        return set()
    titles: list[lib.LibraryMovie | lib.LibraryShow] = [
        *lib.library_movies(conn, libraries),
        *lib.library_shows(conn, libraries),
    ]
    return with_copies(up_next((), recently_added(titles, now)), index)


def with_copies(refs: Collection[str], index: catalog.LibraryIndex) -> set[str]:
    """*refs*, and those of every other copy of their titles: of the same kind and TMDB id."""

    def name(ref: str) -> tuple[str, int | None]:
        return ref.partition("-")[0], index.tmdb_of.get(ref)

    held = {name(ref) for ref in refs if ref in index.tmdb_of}
    return set(refs) | {ref for ref in index.tmdb_of if name(ref) in held}


def asked_cards(
    conn: sqlite3.Connection,
    username: str,
    libraries: list[str],
    index: catalog.LibraryIndex,
    above: Collection[str],
    arrived: Collection[str] = (),
) -> list[dict[str, Any]]:
    """The cards the You asked for row shows *username*, less the titles *above* it. Of those
    *arrived*, which are above only for having just come, what is still to come is the row's."""
    requests = asked.requests_of(conn, username)
    if not requests:
        return []
    row = _Row(
        conn,
        username,
        libraries,
        asked.held_library(conn, username, libraries, index),
        catalog.download_view(),
        held_fields(conn, username, libraries),
        None,
    )
    return [
        c
        for c in row.items(requests, arrived)
        if c["held_ref"] not in above or (c["held_ref"] in arrived and c["state"] != "ready")
    ][:ASKED_SHOWN]


def refs_of(cards: Sequence[dict[str, Any]]) -> set[str]:
    """The names of *cards*' titles: the library's ref, and the card's own."""
    return {ref for card in cards for ref in (card["held_ref"], card["ref"]) if ref}


def above_recent(
    conn: sqlite3.Connection,
    username: str,
    libraries: list[str],
    index: catalog.LibraryIndex,
    recent: Sequence[lib.LibraryMovie | lib.LibraryShow],
    now: datetime,
) -> set[str]:
    """The refs New in the library leaves out: those of Up next and You asked for."""
    continuing = in_progress(conn, username, libraries, now)
    top = with_copies(up_next(continuing, recent), index)
    wished = asked_cards(conn, username, libraries, index, top, () if continuing else top)
    return with_copies(top | refs_of(wished), index)
