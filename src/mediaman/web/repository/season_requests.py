"""What stands against asking for a film or a season, and the record of a season asked for."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Collection
from dataclasses import dataclass, replace
from typing import Literal

from mediaman.domain.downloads.notifications import record_download_notification
from mediaman.domain.engine.api import Title
from mediaman.shared.audit import log_audit
from mediaman.shared.deleted_media import DeletedMedia, redownload_tokens
from mediaman.shared.evicted import says_files_there
from mediaman.shared.time import now_utc
from mediaman.web.repository.watch_library import asked_since, scanned_library_ids

Refusal = Literal["leaving", "removed"]

# The library's rows surely of the show: by any id Plex gave it, or in the engine's folder for it.
_SURELY = (
    "tvdb_id = :tvdb OR tmdb_id = :tmdb OR last_tvdb_id = :tvdb OR last_tmdb_id = :tmdb"
    " OR (:folder != '' AND (file_path = :folder"
    " OR substr(file_path, 1, length(:folder) + 1) = :folder || '/'))"
)
# The seasons of a show: those, and by name those Plex gave no id. Two shows of one name are
# told apart by their years, when more than one apart.
_OF_SHOW = (
    f"season_number IS NOT NULL AND ({_SURELY}"
    " OR (COALESCE(tvdb_id, tmdb_id, last_tvdb_id, last_tmdb_id) IS NULL"
    " AND show_title COLLATE NOCASE IN (SELECT value FROM json_each(:titles))"
    " AND (:year IS NULL OR year IS NULL OR abs(year - :year) <= 1)))"
)


@dataclass(frozen=True, slots=True)
class ShowIds:
    """A show as mediaman's own rows may know it; made by show_ids."""

    tmdb_id: int | None
    tvdb_id: int | None
    titles: tuple[str, ...]
    year: int | None = None
    folder: str = ""

    def params(self) -> dict[str, int | str | None]:
        return {
            "tmdb": self.tmdb_id,
            "tvdb": self.tvdb_id,
            "titles": json.dumps(self.titles),
            "year": self.year,
            "folder": self.folder,
        }


def show_ids(
    conn: sqlite3.Connection,
    tmdb_id: int | None,
    tvdb_id: int | None,
    tracked: Title | None,
    *names: str,
) -> ShowIds:
    """The show under *names*, the engine's name for it and the library's own: a row with no
    id is found by name, and Plex's may not be the engine's. Never pass a name a browser sent."""
    show = ShowIds(tmdb_id, tvdb_id, names)
    if tracked is not None:
        show = ShowIds(tmdb_id, tvdb_id, (*names, tracked.name), tracked.year, tracked.folder)
    # rationale: the interpolated condition is a fixed string; every value is bound
    rows = conn.execute(  # nosec B608
        f"SELECT show_title FROM media_items WHERE season_number IS NOT NULL AND ({_SURELY})"
        " AND show_title IS NOT NULL"
        " UNION SELECT title FROM deleted_media WHERE media_type != 'movie'"
        " AND (tvdb_id = :tvdb OR tmdb_id = :tmdb)",
        show.params(),
    )
    return replace(show, titles=(*show.titles, *(row[0] for row in rows)))


def library_seasons(conn: sqlite3.Connection, show: ShowIds) -> set[int]:
    """The seasons of the show the last scan listed in the scanned libraries."""
    # rationale: the interpolated condition is a fixed string; every value is bound
    rows = conn.execute(  # nosec B608
        f"SELECT season_number FROM media_items WHERE {_OF_SHOW} AND unlisted = 0"
        " AND CAST(plex_library_id AS TEXT) IN (SELECT value FROM json_each(:libraries))",
        {**show.params(), "libraries": json.dumps(scanned_library_ids(conn))},
    )
    return {row[0] for row in rows}


def seasons_gone(
    conn: sqlite3.Connection, show: ShowIds, show_key: str, held: Callable[[], set[int]]
) -> set[int]:
    """The seasons mediaman removed and does not have again, whatever Plex still lists: not
    among those *held* answers, the engine's with files, nor in a row of *show_key* that says so."""
    latest = _last_deletions(conn, show)
    removed = {n for n in latest if n is not None}
    gone = set()
    for number in removed - held() if removed else ():
        # A person's delete drops the row, so any row is one with files; after an eviction the
        # old row stays until the next scan.
        there = "1"
        if _is_automatic(conn, latest[number]):
            there = says_files_there(
                "mi",
                "(SELECT a.created_at FROM audit_log a"
                " WHERE a.id = :audit AND a.media_item_id = mi.id)",
            )
        # rationale: the interpolated condition is a fixed string; every value is bound
        back = conn.execute(  # nosec B608
            "SELECT 1 FROM media_items mi WHERE show_rating_key = :key AND season_number = :n"
            f" AND unlisted = 0 AND {there} LIMIT 1",
            {"key": show_key, "n": number, "audit": latest[number], "now": now_utc().isoformat()},
        ).fetchone()
        if back is None:
            gone.add(number)
    return gone


def season_refusals(
    conn: sqlite3.Connection, show: ShowIds, numbers: Collection[int]
) -> dict[int, Refusal]:
    """Which of the seasons *numbers* stand in the way of being asked for, and how.

    One "leaving" is lined up to be evicted, or being removed, and would be fetched only to go.
    One "removed" an admin deleted by hand, and nobody downloaded it again since: it is for an
    admin to bring back, as Re-download is. One mediaman evicted for room is for anyone to ask
    for, so it is not refused (see season_standing).
    """
    return season_standing(conn, show, numbers)[0]


def season_standing(
    conn: sqlite3.Connection, show: ShowIds, numbers: Collection[int]
) -> tuple[dict[int, Refusal], set[int]]:
    """The refusals of season_refusals and the seasons mediaman removed on its own and nobody downloaded again since, with each season
    classified once."""
    by_hand, evicted = _removals(conn, show, numbers)
    refused: dict[int, Refusal] = dict.fromkeys(by_hand, "removed")
    refused.update(dict.fromkeys(_leaving(conn, show) & set(numbers), "leaving"))
    return refused, evicted


def _leaving(conn: sqlite3.Connection, show: ShowIds, *, begun: bool = False) -> set[int]:
    """The seasons whose removal is lined up (an eviction about to begin) or under way; with
    *begun* only the latter."""
    # rationale: the interpolated conditions are fixed strings; every value is bound
    scheduled = "" if begun else "sa.delete_status IS NULL OR sa.delete_status = 'pending' OR "
    rows = conn.execute(  # nosec B608
        f"SELECT season_number FROM media_items mi WHERE {_OF_SHOW} AND ("
        "EXISTS (SELECT 1 FROM scheduled_actions sa WHERE sa.media_item_id = mi.id"
        " AND sa.action = 'scheduled_deletion' AND sa.token_used = 0"
        f" AND ({scheduled}sa.delete_status = 'deleting'))"
        " OR EXISTS (SELECT 1 FROM delete_intents di WHERE di.media_item_id = mi.id"
        " AND di.completed_at IS NULL AND di.last_error IS NULL))",
        show.params(),
    )
    return {row[0] for row in rows}


def seasons_being_deleted(conn: sqlite3.Connection, show: ShowIds) -> set[int]:
    """The seasons whose removal has begun, or waits to be finished: their files may be here still."""
    return _leaving(conn, show, begun=True)


def film_being_deleted(conn: sqlite3.Connection, tmdb_id: int) -> bool:
    """Whether the film's removal has begun, or waits to be finished."""
    return (
        conn.execute(
            "SELECT 1 FROM media_items mi WHERE season_number IS NULL"
            " AND (tmdb_id = ? OR last_tmdb_id = ?) AND ("
            "EXISTS (SELECT 1 FROM scheduled_actions sa WHERE sa.media_item_id = mi.id"
            " AND sa.action = 'scheduled_deletion' AND sa.token_used = 0"
            " AND sa.delete_status = 'deleting')"
            " OR EXISTS (SELECT 1 FROM delete_intents di WHERE di.media_item_id = mi.id"
            " AND di.completed_at IS NULL AND di.last_error IS NULL))",
            (tmdb_id, tmdb_id),
        ).fetchone()
        is not None
    )


def _last_deletions(conn: sqlite3.Connection, show: ShowIds) -> dict[int | None, int]:
    """The audit id of the latest deletion of each season; under None, one recorded without a
    season, which was of any of them."""
    rows = conn.execute(
        "SELECT season_number, MAX(audit_id) FROM deleted_media WHERE media_type != 'movie'"
        " AND (tvdb_id = :tvdb OR tmdb_id = :tmdb"
        " OR (tvdb_id IS NULL AND tmdb_id IS NULL"
        " AND title COLLATE NOCASE IN (SELECT value FROM json_each(:titles))))"
        " GROUP BY season_number",
        show.params(),
    ).fetchall()
    return {row[0]: row[1] for row in rows}


def _is_automatic(conn: sqlite3.Connection, audit_id: int) -> bool:
    """Whether mediaman removed it on its own: an eviction, or a scheduled deletion, which
    carries no actor and has no delete intent (an admin's has one that did not fail, even where
    it is confirmed later by the verifier, which writes no actor either)."""
    return (
        conn.execute(
            "SELECT 1 FROM audit_log a WHERE a.id = ? AND (a.action = 'evicted' OR"
            " (a.action = 'deleted' AND a.actor IS NULL AND NOT EXISTS"
            " (SELECT 1 FROM delete_intents di WHERE di.media_item_id = a.media_item_id"
            " AND di.last_error IS NULL)))",
            (audit_id,),
        ).fetchone()
        is not None
    )


def film_removed_by_hand(conn: sqlite3.Connection, tmdb_id: int) -> bool:
    """Whether an admin deleted the film, and nobody downloaded it again since."""
    row = conn.execute(
        "SELECT audit_id, media_type, title, season_number, tmdb_id, tvdb_id FROM deleted_media"
        " WHERE media_type = 'movie' AND tmdb_id = ? ORDER BY audit_id DESC LIMIT 1",
        (tmdb_id,),
    ).fetchone()
    if row is None or _is_automatic(conn, row["audit_id"]):
        return False
    return row["audit_id"] not in asked_since(conn, [row])


def _removals(
    conn: sqlite3.Connection, show: ShowIds, numbers: Collection[int]
) -> tuple[set[int], set[int]]:
    """The seasons last removed by hand, and those last removed automatically, that nobody
    downloaded again since."""
    latest = _last_deletions(conn, show)
    of_any = latest.get(None, 0)
    by_hand: set[int] = set()
    automatic: set[int] = set()
    for number in numbers:
        audit_id = max(latest.get(number, 0), of_any)
        if audit_id and not _downloaded_since(conn, show, number, audit_id):
            (automatic if _is_automatic(conn, audit_id) else by_hand).add(number)
    return by_hand, automatic


def _downloaded_since(conn: sqlite3.Connection, show: ShowIds, number: int, audit_id: int) -> bool:
    tokens = redownload_tokens(
        DeletedMedia(audit_id, "tv_season", show.tmdb_id, show.tvdb_id, number, "")
    )
    # rationale: only "?" placeholders are interpolated; every value is bound
    found = conn.execute(  # nosec B608
        "SELECT 1 FROM audit_log WHERE id > ? AND action IN ('downloaded', 're_downloaded')"
        f" AND media_item_id IN ({','.join('?' * len(tokens))}) LIMIT 1",
        (audit_id, *tokens),
    ).fetchone()
    return found is not None


def record_season(
    conn: sqlite3.Connection,
    show: ShowIds,
    *,
    title: str,
    number: int,
    actor: str,
    email: str | None,
    added: bool,
    was_removed: bool,
) -> Refusal | None:
    """Record the season *actor* asked for, or answer which deletion of it has begun since: one
    recorded as asked for after its deletion would be left wanted by that. One scheduled for
    deletion meanwhile is as if it had been after.

    The download is audited when they *added* it, and else when it has no line yet since it was
    last deleted: one added whose answer, or line, was lost. It is named by its show's id and its
    number, as a re-download is, so a deletion of another season of the show is not taken for one
    asked for again. *was_removed* says that the season had been deleted when it was asked for.
    """
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        if number in _leaving(conn, show, begun=True):
            return "leaving"
        if not was_removed and _removals(conn, show, {number})[0]:
            return "removed"
        latest = _last_deletions(conn, show)
        deleted = max(latest.get(number, 0), latest.get(None, 0))
        by = f" by {actor}" if actor else ""  # an ask from an address alone names nobody
        detail = f"Added season {number} of '{title}'{by}"
        if not added:
            detail = f"Asked for season {number} of '{title}'{by}; it was wanted already"
        if added or not _downloaded_since(conn, show, number, deleted):
            log_audit(conn, f"tvdb:{show.tvdb_id}:s{number}", "downloaded", detail, actor=actor)
        record_download_notification(
            conn,
            email=email or "",
            title=title,
            media_type="tv",
            tmdb_id=show.tmdb_id,
            tvdb_id=show.tvdb_id,
            service="sonarr",
            season_number=number,
            username=actor or None,
        )
    return None
