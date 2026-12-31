"""What the engine should download, and the eviction rules that keep it from re-downloading.

Eviction is the owner's own deletion of watched media, so an evicted title or season
stays unmonitored until a person asks for it again (``redownload``). Whether a file is
below the profile's cutoff is the caller's call: ``below_cutoff`` is passed in, and this
module never ranks qualities. Each write commits before it returns, as the state store's do.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Collection, Mapping
from typing import Any

from mediaman.domain.engine.api import STOPPED
from mediaman.domain.engine.library.namesakes import (
    FILMS_NOT_THERE_SQL,
    NOT_THERE_SQL,
)
from mediaman.domain.engine.library.store import (
    ALONE,
    WAS_WANTED,
    _table,
    show_evicted,
    unknown_quality_at_cutoff,
)
from mediaman.domain.engine.state import (
    RESET_ATTEMPTS_SQL,
    TRIED_ANOTHER,
    count_anew,
    own_transaction,
)

# The file row and the title's profile: its own, else its library's, with the title's
# overrides on top. None when neither the title nor its library names a profile.
BelowCutoff = Callable[[sqlite3.Row, Mapping[str, Any] | None], bool]

_FIXED_PROFILE_FIELDS = frozenset({"id", "name", "kind"})

# Wanting a show follows its new seasons, but never narrows 'future' (only seasons yet to air)
# to 'all': an owner's choice of 'future' stands.
_FOLLOW_NEW = "monitor_new = CASE WHEN monitor_new = 'none' THEN 'all' ELSE monitor_new END"
_FOLLOW_AGAIN = f"UPDATE engine_series SET evicted_whole = 0, {_FOLLOW_NEW} WHERE id = ?"


class _Profiles:
    """Every profile, read once, resolved per title on demand."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        rows = conn.execute("SELECT * FROM engine_quality_profiles").fetchall()
        self._rows: dict[int, dict[str, Any]] = {r["id"]: dict(r) for r in rows}
        self._resolved: dict[tuple[int | None, str | None], dict[str, Any] | None] = {}

    def resolve(self, profile_id: int | None, overrides: str | None) -> dict[str, Any] | None:
        key = (profile_id, overrides)
        if key not in self._resolved:
            self._resolved[key] = self._apply(profile_id, overrides)
        return self._resolved[key]

    def _apply(self, profile_id: int | None, overrides: str | None) -> dict[str, Any] | None:
        base = self._rows.get(profile_id) if profile_id is not None else None
        if base is None:
            return None
        changes = json.loads(overrides) if overrides else {}
        if not isinstance(changes, dict):
            raise ValueError(f"profile overrides must be an object: {overrides!r}")
        unknown = set(changes) - (set(base) - _FIXED_PROFILE_FIELDS)
        if unknown:
            raise ValueError(f"unknown profile override fields: {sorted(unknown)}")
        profile = dict(base)
        for name, value in changes.items():
            # Stored as the profile row holds it: 0/1 flags, JSON text for lists.
            if isinstance(value, bool):
                value = int(value)
            elif isinstance(value, list | dict):
                value = json.dumps(value)
            profile[name] = value
        return profile


def _needs_file(
    file_row: sqlite3.Row | None, profile: Mapping[str, Any] | None, below: BelowCutoff
) -> bool:
    if file_row is None:
        return True
    if file_row["upgrades_stopped"]:
        return False
    if unknown_quality_at_cutoff(file_row):
        return False
    return below(file_row, profile)


# The episodes asking for a season again wants: the listed ones, those with a file or kept
# by a person, and, in a season the source lacks altogether, all of them, which came with the
# library and are real. One yet to air, or with no date, is searched for once it has aired.
# One already wanted is left as it is.
_LISTED = (
    "(e.gone_from_source_at IS NULL OR e.numbering_settled = 1 OR NOT EXISTS ("
    "SELECT 1 FROM engine_episodes l WHERE l.series_id = e.series_id"
    " AND l.season_number = e.season_number AND l.gone_from_source_at IS NULL))"
)
_ASKABLE = f"(e.file_id IS NOT NULL OR {_LISTED})"
# Of engine_episodes e: its number is still looked for. Nothing is under one the source no longer
# has, but where the series has its own.
LOOKED_FOR = (
    f"({_LISTED} OR EXISTS (SELECT 1 FROM engine_series f"
    " WHERE f.id = e.series_id AND f.numbering_source = 'frozen'))"
)

_EPISODES_FROM = (
    " FROM engine_episodes e"
    " JOIN engine_series s ON s.id = e.series_id"
    " JOIN engine_seasons n ON n.series_id = e.series_id AND n.season_number = e.season_number"
)
_EPISODES_WHERE = (
    " WHERE s.monitored = 1 AND n.monitored = 1 AND n.evicted_at IS NULL AND e.monitored = 1"
    f" AND {LOOKED_FOR}"
)
_MOVIES_FROM = " FROM engine_movies m"
_MOVIES_WHERE = " WHERE m.monitored = 1 AND m.evicted_at IS NULL"


def _wanted(
    conn: sqlite3.Connection,
    titles_sql: str,
    files_sql: str,
    below_cutoff: BelowCutoff,
) -> list[sqlite3.Row]:
    rows = conn.execute(titles_sql).fetchall()
    files = {f["id"]: f for f in conn.execute(files_sql)}
    profiles = _Profiles(conn)
    return [
        row
        for row in rows
        if _needs_file(
            files.get(row["file_id"]),
            profiles.resolve(row["resolved_profile_id"], row["resolved_overrides"]),
            below_cutoff,
        )
    ]


def wanted_episodes(conn: sqlite3.Connection, below_cutoff: BelowCutoff) -> list[sqlite3.Row]:
    """Monitored episodes of monitored, non-evicted seasons with no file or a file below cutoff;
    one that is being replaced as another show's (``namesakes.NOT_THERE``) counts as none.

    Each row is the episode's, plus resolved_profile_id and resolved_overrides.
    """
    return _wanted(
        conn,
        "SELECT e.*, COALESCE(s.profile_id, l.profile_id) AS resolved_profile_id,"
        " s.profile_overrides AS resolved_overrides"
        + _EPISODES_FROM
        + " LEFT JOIN engine_library_settings l ON l.plex_library_id = s.plex_library_id"
        + _EPISODES_WHERE
        + " ORDER BY e.series_id, e.season_number, e.episode_number, e.id",
        "SELECT f.*"
        + _EPISODES_FROM
        + " JOIN engine_episode_files f ON f.id = e.file_id"
        + _EPISODES_WHERE
        + f" AND f.id NOT IN ({NOT_THERE_SQL})",
        below_cutoff,
    )


def wanted_movies(conn: sqlite3.Connection, below_cutoff: BelowCutoff) -> list[sqlite3.Row]:
    """Monitored, non-evicted movies with no file or a file below cutoff; one a person has replaced
    as another film's counts as none.

    Each row is the movie's, plus resolved_profile_id and resolved_overrides.
    """
    return _wanted(
        conn,
        "SELECT m.*, COALESCE(m.profile_id, l.profile_id) AS resolved_profile_id,"
        " m.profile_overrides AS resolved_overrides"
        + _MOVIES_FROM
        + " LEFT JOIN engine_library_settings l ON l.plex_library_id = m.plex_library_id"
        + _MOVIES_WHERE
        + " ORDER BY m.id",
        "SELECT f.*"
        + _MOVIES_FROM
        + " JOIN engine_movie_files f ON f.id = m.file_id"
        + _MOVIES_WHERE
        + f" AND f.id NOT IN ({FILMS_NOT_THERE_SQL})",
        below_cutoff,
    )


def mark_evicted(
    conn: sqlite3.Connection,
    kind: str,
    title_id: int,
    season: int | None,
    now: str,
    *,
    files: Collection[int] | None = None,
) -> list[int]:
    """Record an eviction: set evicted_at, unmonitor and clear the file link, in one transaction.
    Given *files*, only the links to those: a file that is still there stays on record.

    *kind* is ``"series"`` (with the *season* evicted) or ``"movie"``. Safe to call before
    the files are deleted from disk, so a crash between the two cannot trigger a re-download.
    Returns the ids of the active grabs for that season or movie, for the caller to cancel.
    """
    _table(kind)
    if kind == "series" and season is None:
        raise ValueError("evicting a series needs a season")
    with own_transaction(conn):
        if kind == "movie":
            link, ids = _cleared_link(files)
            cur = conn.execute(
                "UPDATE engine_movies SET evicted_at = ?, monitored = 0,"
                f" file_id = {link} WHERE id = ?",
                (now, *ids, title_id),
            )
            if cur.rowcount == 0:
                raise LookupError(f"no movie {title_id}")
            return _movie_grabs(conn, title_id)
        if conn.execute("SELECT 1 FROM engine_series WHERE id = ?", (title_id,)).fetchone() is None:
            raise LookupError(f"no series {title_id}")
        assert season is not None  # checked above
        _evict_season(conn, title_id, season, now, files)
        return _season_grabs(conn, title_id, [season])


def _cleared_link(files: Collection[int] | None) -> tuple[str, tuple[int, ...]]:
    """The SQL for a ``file_id`` once its link is cleared, if to one of *files* (None: to any)."""
    if files is None:
        return "NULL", ()
    marks = ", ".join("?" for _ in files)
    return f"CASE WHEN file_id IN ({marks}) THEN NULL ELSE file_id END", tuple(files)


def _evict_season(
    conn: sqlite3.Connection,
    series_id: int,
    season: int,
    now: str,
    files: Collection[int] | None,
) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO engine_seasons (series_id, season_number) VALUES (?, ?)",
        (series_id, season),
    )
    conn.execute(
        "UPDATE engine_seasons SET evicted_at = ?, monitored = 0"
        " WHERE series_id = ? AND season_number = ?",
        (now, series_id, season),
    )
    # An unlisted episode keeps whether it was had or wanted, which asking again cannot learn
    # from the source. The season's eviction is what stops any search meanwhile.
    link, ids = _cleared_link(files)
    conn.execute(
        "UPDATE engine_episodes SET monitored = CASE WHEN gone_from_source_at IS NOT NULL"
        " THEN monitored OR file_id IS NOT NULL ELSE 0 END,"
        f" file_id = {link} WHERE series_id = ? AND season_number = ?",
        (*ids, series_id, season),
    )


def _seasons_of(conn: sqlite3.Connection, series_id: int) -> list[int]:
    rows = conn.execute(
        "SELECT season_number FROM engine_seasons WHERE series_id = ? ORDER BY season_number",
        (series_id,),
    )
    return [r[0] for r in rows]


# A grab holds its items while it is active. One held with none of them is a failed download
# kept for its video, which goes once nothing it was for is wanted or in the library any more.
_HOLDS = """(i.active = 1 OR (g.state = 'held' AND NOT EXISTS (
    SELECT 1 FROM engine_grab_items o
    LEFT JOIN engine_movies m ON m.id = o.movie_id
    LEFT JOIN engine_episodes p ON p.id = o.episode_id
    LEFT JOIN engine_seasons n ON n.series_id = p.series_id AND n.season_number = p.season_number
    WHERE o.grab_id = g.id AND (
        m.monitored = 1 OR m.file_id IS NOT NULL OR p.file_id IS NOT NULL
        OR (p.monitored = 1 AND n.evicted_at IS NULL)))))"""
_ITEMS = "engine_grab_items i JOIN engine_grabs g ON g.id = i.grab_id"


def _season_grabs(conn: sqlite3.Connection, series_id: int, seasons: Collection[int]) -> list[int]:
    """The active grabs for these seasons of the series, and the kept ones to drop (_HOLDS)."""
    marks = ", ".join("?" for _ in seasons)
    rows = conn.execute(
        f"SELECT DISTINCT i.grab_id FROM {_ITEMS}"
        " JOIN engine_episodes e ON e.id = i.episode_id"
        f" WHERE {_HOLDS} AND e.series_id = ? AND e.season_number IN ({marks})"
        " ORDER BY i.grab_id",
        (series_id, *seasons),
    ).fetchall()
    return [r[0] for r in rows]


def _movie_grabs(conn: sqlite3.Connection, movie_id: int) -> list[int]:
    rows = conn.execute(
        f"SELECT DISTINCT i.grab_id FROM {_ITEMS}"
        f" WHERE {_HOLDS} AND i.movie_id = ? ORDER BY i.grab_id",
        (movie_id,),
    ).fetchall()
    return [r[0] for r in rows]


def evict_series(
    conn: sqlite3.Connection,
    series_id: int,
    now: str,
    *,
    files: Collection[int] | None = None,
) -> list[int]:
    """Evict every season of a series, and every season the source adds later, in one
    transaction (see ``mark_evicted``). Returns the ids of the active grabs, for the caller to
    cancel."""
    with own_transaction(conn):
        if (
            conn.execute("SELECT 1 FROM engine_series WHERE id = ?", (series_id,)).fetchone()
            is None
        ):
            raise LookupError(f"no series {series_id}")
        seasons = _seasons_of(conn, series_id)
        for season in seasons:
            _evict_season(conn, series_id, season, now, files)
        conn.execute(
            "UPDATE engine_series SET monitor_new = 'none', evicted_whole = 1 WHERE id = ?",
            (series_id,),
        )
        return _season_grabs(conn, series_id, seasons)


_MOVIE_FILES = (
    "UPDATE engine_movie_files SET upgrades_stopped = ? WHERE id IN"
    " (SELECT file_id FROM engine_movies WHERE id = ?)"
)
_EPISODE_FILES = (
    "UPDATE engine_episode_files SET upgrades_stopped = ? WHERE id IN"
    " (SELECT file_id FROM engine_episodes WHERE "
)


def stop_upgrades(conn: sqlite3.Connection, grab_id: int) -> None:
    """A person stopped this download: nothing takes the place of the files it was to replace
    by itself until they are wanted again. An episode or a film whose file is another title's
    counts as having none, so it is what is no longer wanted."""
    with own_transaction(conn):
        items = conn.execute(
            "SELECT episode_id, movie_id FROM engine_grab_items WHERE grab_id = ?", (grab_id,)
        ).fetchall()
        for item in items:
            if item["movie_id"] is not None:
                conn.execute(_MOVIE_FILES, (1, item["movie_id"]))
                conn.execute(
                    "UPDATE engine_movies SET monitored = 0"
                    f" WHERE id = ? AND file_id IN ({FILMS_NOT_THERE_SQL})",
                    (item["movie_id"],),
                )
            else:
                conn.execute(_EPISODE_FILES + "id = ?)", (1, item["episode_id"]))
                conn.execute(
                    "UPDATE engine_episodes SET monitored = 0"
                    f" WHERE id = ? AND file_id IN ({NOT_THERE_SQL})",
                    (item["episode_id"],),
                )


def copies_stopped(
    conn: sqlite3.Connection, kind: str, title_id: int, episodes: Collection[int] = ()
) -> bool:
    """Whether a person stopped another copy of the file of the movie, or of any of these
    episodes (by id), or switched it off, and nobody has wanted it again since."""
    marks = ", ".join("?" for _ in episodes)
    sql = (
        "SELECT 1 FROM engine_movies m JOIN engine_movie_files f ON f.id = m.file_id"
        " WHERE m.id = ? AND f.upgrades_stopped = 1"
        if kind == "movie"
        else "SELECT 1 FROM engine_episodes e JOIN engine_episode_files f ON f.id = e.file_id"
        f" WHERE e.series_id = ? AND e.id IN ({marks}) AND f.upgrades_stopped = 1"
    )
    ids = () if kind == "movie" else tuple(episodes)
    return conn.execute(sql, (title_id, *ids)).fetchone() is not None


def unfollow(conn: sqlite3.Connection, series_id: int) -> None:
    """The seasons the source adds later are not wanted."""
    with own_transaction(conn):
        conn.execute("UPDATE engine_series SET monitor_new = 'none' WHERE id = ?", (series_id,))


def file_vanished(conn: sqlite3.Connection, kind: str, file_id: int) -> int:
    """A scan found a file gone: unmonitor the episodes (kind ``"episode"``) or movie whose
    current file it still is. A file already replaced changes nothing. Returns the rows changed.
    """
    if kind == "episode":
        table = "engine_episodes"
    elif kind == "movie":
        table = "engine_movies"
    else:
        raise ValueError(f"unknown item kind: {kind!r}")
    with own_transaction(conn):
        cur = conn.execute(
            f"UPDATE {table} SET monitored = 0, file_id = NULL WHERE file_id = ?", (file_id,)
        )
    return cur.rowcount


def _chosen_now(
    conn: sqlite3.Connection, series_id: int, seasons: Collection[int], *, wanted_now: bool
) -> None:
    """Have what a person chose now of these seasons stand once a file the show let go of is back,
    when it would else be wanted as it was before."""
    show = f"{WAS_WANTED}engine_series:{series_id}"
    if wanted_now:
        # The show stays wanted: no season comes back on that was only on under one that was not.
        conn.execute(
            "UPDATE engine_meta SET value = '0' WHERE key GLOB ? AND EXISTS"
            " (SELECT 1 FROM engine_meta WHERE key = ? AND value = '0')",
            (f"{WAS_WANTED}engine_seasons:{series_id}:*", show),
        )
        conn.execute(_FORGET, (show,))
    for season in seasons:
        conn.execute(_FORGET, (f"{WAS_WANTED}engine_seasons:{series_id}:{season}",))
        conn.execute(
            f"DELETE FROM engine_meta WHERE key IN (SELECT '{WAS_WANTED}engine_episodes:' || id"
            " FROM engine_episodes WHERE series_id = ? AND season_number = ?)",
            (series_id, season),
        )


def redownload(
    conn: sqlite3.Connection, kind: str, title_id: int, season: int | None = None, *, now: str
) -> None:
    """A person asked again: the only way evicted_at is cleared.

    Monitors what was evicted, and the series it belongs to (eviction is per season, so
    the series' other seasons keep their own state), and forgets past search failures.
    Of the episodes no source lists, in a season it lists in part, only those had, wanted
    or kept by a person are wanted again.
    """
    _table(kind)
    if kind == "series" and season is None:
        raise ValueError("a series redownload needs a season")
    with own_transaction(conn):
        if kind == "movie":
            cur = conn.execute(
                "UPDATE engine_movies SET evicted_at = NULL, monitored = 1 WHERE id = ?",
                (title_id,),
            )
            if cur.rowcount == 0:
                raise LookupError(f"no movie {title_id}")
            conn.execute(_FORGET, (f"{WAS_WANTED}engine_movies:{title_id}",))
            conn.execute(RESET_ATTEMPTS_SQL, ("movie", title_id, -1, now))
            conn.execute(_MOVIE_FILES, (0, title_id))
            return
        assert season is not None  # checked above
        _redownload_season(conn, title_id, season, now)


# Before a season of a show that is not wanted is: what else of it was once switched on stays out.
_ONLY_WHAT_IS_ASKED = (
    "UPDATE engine_seasons SET monitored = 0 WHERE series_id = ?"
    " AND series_id IN (SELECT id FROM engine_series WHERE monitored = 0)"
)


_FORGET = "DELETE FROM engine_meta WHERE key = ?"


def _redownload_season(conn: sqlite3.Connection, series_id: int, season: int, now: str) -> None:
    conn.execute(_ONLY_WHAT_IS_ASKED, (series_id,))
    conn.execute(_FORGET, (f"{ALONE}{series_id}:{season}",))
    cur = conn.execute(
        "UPDATE engine_seasons SET evicted_at = NULL, monitored = 1"
        " WHERE series_id = ? AND season_number = ?",
        (series_id, season),
    )
    if cur.rowcount == 0:
        raise LookupError(f"no season {season} of series {series_id}")
    _chosen_now(conn, series_id, [season], wanted_now=True)
    conn.execute("UPDATE engine_series SET monitored = 1 WHERE id = ?", (series_id,))
    conn.execute(
        "UPDATE engine_episodes AS e SET monitored = 1"
        f" WHERE series_id = ? AND season_number = ? AND {_ASKABLE}",
        (series_id, season),
    )
    conn.execute(RESET_ATTEMPTS_SQL, ("tv", series_id, season, now))
    count_anew(conn, series_id, season, now)
    conn.execute(_EPISODE_FILES + "series_id = ? AND season_number = ?)", (0, series_id, season))


def redownload_series(
    conn: sqlite3.Connection, series_id: int, seasons: Collection[int] | None, now: str
) -> None:
    """A person asked again for these seasons, or with *seasons* None for the whole show, in
    one transaction. Only the whole show clears the eviction of Specials (they stay unwanted)
    and wants the seasons the source adds later. LookupError for a season it does not have."""
    with own_transaction(conn):
        have = _seasons_of(conn, series_id)
        if (
            not have
            and conn.execute("SELECT 1 FROM engine_series WHERE id = ?", (series_id,)).fetchone()
            is None
        ):
            raise LookupError(f"no series {series_id}")
        for season in have if seasons is None else seasons:
            if season == 0 and seasons is None:
                conn.execute(
                    "UPDATE engine_seasons SET evicted_at = NULL"
                    " WHERE series_id = ? AND season_number = 0",
                    (series_id,),
                )
            else:
                _redownload_season(conn, series_id, season, now)
        if seasons is None:
            conn.execute(_FOLLOW_AGAIN, (series_id,))


def follow_later(conn: sqlite3.Connection, series_id: int) -> None:
    """Want the seasons the source adds later, of a show evicted as a whole too: a person
    asked for all of it."""
    with own_transaction(conn):
        conn.execute(_FOLLOW_AGAIN, (series_id,))


def unmonitor(
    conn: sqlite3.Connection,
    kind: str,
    title_id: int,
    seasons: Collection[int] | None,
    now: str,
) -> list[int]:
    """Stop wanting a movie, or these seasons of a series (all of them, and the seasons the
    source adds later, when *seasons* is None), in one transaction. Files and any eviction
    stay as they are, another copy of a file is stopped, and the search count starts again. Returns the ids of the active grabs,
    for the caller to cancel. LookupError for a title or season it does not have."""
    _table(kind)
    with own_transaction(conn):
        if kind == "movie":
            if seasons is not None:
                raise ValueError("a movie has no seasons")
            cur = conn.execute("UPDATE engine_movies SET monitored = 0 WHERE id = ?", (title_id,))
            if cur.rowcount == 0:
                raise LookupError(f"no movie {title_id}")
            conn.execute(_FORGET, (f"{WAS_WANTED}engine_movies:{title_id}",))
            conn.execute(RESET_ATTEMPTS_SQL, ("movie", title_id, -1, now))
            conn.execute(_MOVIE_FILES, (1, title_id))
            return _movie_grabs(conn, title_id)
        have = _seasons_of(conn, title_id)
        targets = have if seasons is None else sorted(seasons)
        if missing := set(targets) - set(have):
            raise LookupError(f"no season {sorted(missing)} of series {title_id}")
        _chosen_now(conn, title_id, targets, wanted_now=False)
        for season in targets:
            conn.execute(
                "UPDATE engine_seasons SET monitored = 0 WHERE series_id = ? AND season_number = ?",
                (title_id, season),
            )
            conn.execute(
                "UPDATE engine_episodes SET monitored = 0 WHERE series_id = ? AND season_number = ?",
                (title_id, season),
            )
            conn.execute(RESET_ATTEMPTS_SQL, ("tv", title_id, season, now))
            conn.execute(
                _EPISODE_FILES + "series_id = ? AND season_number = ?)", (1, title_id, season)
            )
        if seasons is None:
            conn.execute("UPDATE engine_series SET monitor_new = 'none' WHERE id = ?", (title_id,))
        return _season_grabs(conn, title_id, targets)


def want(
    conn: sqlite3.Connection,
    kind: str,
    title_id: int,
    seasons: Collection[int] = (),
    *,
    follow: bool = False,
) -> None:
    """Want a movie, or these seasons of a series, except what is evicted: only ``redownload``
    clears an eviction. Of a series not wanted before, no other season is. With *follow*, the
    seasons the source adds later are wanted too, unless the whole show was evicted. LookupError
    for a title or season it does not have."""
    _table(kind)
    with own_transaction(conn):
        if kind == "movie":
            cur = conn.execute(
                "UPDATE engine_movies SET monitored = 1 WHERE id = ? AND evicted_at IS NULL",
                (title_id,),
            )
            if (
                cur.rowcount == 0
                and not conn.execute(
                    "SELECT 1 FROM engine_movies WHERE id = ?", (title_id,)
                ).fetchone()
            ):
                raise LookupError(f"no movie {title_id}")
            if cur.rowcount:
                conn.execute(_FORGET, (f"{WAS_WANTED}engine_movies:{title_id}",))
            conn.execute(_MOVIE_FILES, (0, title_id))
            return
        if conn.execute("SELECT 1 FROM engine_series WHERE id = ?", (title_id,)).fetchone() is None:
            raise LookupError(f"no series {title_id}")
        if missing := set(seasons) - set(_seasons_of(conn, title_id)):
            raise LookupError(f"no season {sorted(missing)} of series {title_id}")
        conn.execute(_ONLY_WHAT_IS_ASKED, (title_id,))
        for season in seasons:
            conn.execute(
                _EPISODE_FILES + "series_id = ? AND season_number = ?)", (0, title_id, season)
            )
            cur = conn.execute(
                "UPDATE engine_seasons SET monitored = 1"
                " WHERE series_id = ? AND season_number = ? AND evicted_at IS NULL",
                (title_id, season),
            )
            if cur.rowcount:
                _chosen_now(conn, title_id, [season], wanted_now=True)
                conn.execute(_FORGET, (f"{ALONE}{title_id}:{season}",))
                conn.execute(
                    "UPDATE engine_episodes AS e SET monitored = 1"
                    f" WHERE series_id = ? AND season_number = ? AND {_ASKABLE}",
                    (title_id, season),
                )
        conn.execute("UPDATE engine_series SET monitored = 1 WHERE id = ?", (title_id,))
        if follow and not show_evicted(conn, title_id):
            conn.execute(f"UPDATE engine_series SET {_FOLLOW_NEW} WHERE id = ?", (title_id,))


# The wanted episodes a stopped download was to bring beside the chosen ones, but for those of
# which a person stopped another copy too.
_BESIDE = """monitored = 1 AND id IN (
    SELECT i.episode_id FROM engine_grab_items i JOIN engine_grabs g ON g.id = i.grab_id
    WHERE g.state = 'cancelled' AND g.last_error = ? AND EXISTS (
        SELECT 1 FROM engine_grab_items c WHERE c.grab_id = g.id AND c.episode_id IN ({chosen})))
    AND id NOT IN (
    SELECT i.episode_id FROM engine_grab_items i JOIN engine_grabs g ON g.id = i.grab_id
    WHERE i.episode_id IS NOT NULL AND g.state = 'cancelled' AND g.last_error IN (?, ?)
    AND NOT EXISTS (
        SELECT 1 FROM engine_grab_items c WHERE c.grab_id = g.id AND c.episode_id IN ({chosen}))))"""


# The episodes of a season that are not wanted and are here; one whose file is another show's is not.
_HERE_AND_OFF = (
    "series_id = ? AND season_number = ? AND monitored = 0 AND file_id IS NOT NULL"
    f" AND file_id NOT IN ({NOT_THERE_SQL})"
)


class SeasonEvicted(Exception):
    """An episode asked for is in an evicted season; nothing was changed."""


def set_episodes_wanted(
    conn: sqlite3.Connection,
    series_id: int,
    episodes: Collection[tuple[int, int]],
    wanted_now: bool,
    *,
    copies: bool = True,
    for_season: bool = False,
) -> list[int]:
    """Want, or stop wanting, these (season, number) episodes of a series, in one transaction.

    An episode is searched for only with the show, its season and itself all wanted. Wanting one
    of a season not wanted wants that season with only the episodes given; wanting one of a show
    not wanted first sets the show's other seasons unwanted, so that only what was asked for
    becomes wanted. With *copies*, a download a person stopped that was to bring one of them may
    again replace the files it was to replace beside. *for_season* says the season was asked
    for, of which these are what is missing: what is here of it is wanted too, with other copies
    of it stopped where it was not, and so is what is listed later. Raises SeasonEvicted,
    changing nothing, for an episode of an evicted season, ValueError for one the show does not
    have, LookupError for no series. Returns, when stopping, the ids of the active grabs every
    episode of which is now unwanted, for the caller to cancel; else nothing."""
    picked = set(episodes)
    with own_transaction(conn):
        show = conn.execute(
            "SELECT monitored FROM engine_series WHERE id = ?", (series_id,)
        ).fetchone()
        if show is None:
            raise LookupError(f"no series {series_id}")
        ids: dict[tuple[int, int], int] = {}
        # Of two episodes at one number, the one the source lists wins.
        for r in conn.execute(
            "SELECT id, season_number, episode_number FROM engine_episodes WHERE series_id = ?"
            " ORDER BY gone_from_source_at IS NULL, id",
            (series_id,),
        ):
            ids[(r["season_number"], r["episode_number"])] = r["id"]
        if missing := picked - set(ids):
            raise ValueError(f"no episode {sorted(missing)} of series {series_id}")
        seasons = {
            r["season_number"]: r
            for r in conn.execute(
                "SELECT season_number, monitored, evicted_at FROM engine_seasons"
                " WHERE series_id = ?",
                (series_id,),
            )
        }
        touched = sorted({s for s, _ in picked})
        chosen = [ids[e] for e in sorted(picked)]
        marks = ", ".join("?" for _ in chosen)
        if not wanted_now:
            conn.execute(f"UPDATE engine_episodes SET monitored = 0 WHERE id IN ({marks})", chosen)
            before = [(f"{WAS_WANTED}engine_episodes:{episode}",) for episode in chosen]
            conn.executemany(_FORGET, before)
            conn.executemany(_EPISODE_FILES + "id = ?)", [(1, episode) for episode in chosen])
            rows = conn.execute(
                f"SELECT DISTINCT i.grab_id FROM {_ITEMS}"
                f" WHERE {_HOLDS} AND i.episode_id IN ({marks})"
                " AND NOT EXISTS (SELECT 1 FROM engine_grab_items o"
                " JOIN engine_episodes e ON e.id = o.episode_id"
                " WHERE o.grab_id = i.grab_id AND e.monitored = 1)"
                " ORDER BY i.grab_id",
                chosen,
            ).fetchall()
            return [r[0] for r in rows]
        if any(s in seasons and seasons[s]["evicted_at"] is not None for s in touched):
            raise SeasonEvicted(f"a season of series {series_id} asked for is evicted")
        _chosen_now(conn, series_id, touched, wanted_now=True)
        show_wanted = bool(show["monitored"])
        conn.execute(_ONLY_WHAT_IS_ASKED, (series_id,))
        for season in touched:
            row = seasons.get(season)
            alone = f"{ALONE}{series_id}:{season}"
            if for_season:
                conn.execute(_FORGET, (alone,))
            if not (show_wanted and row is not None and row["monitored"]):
                if not for_season:
                    conn.execute(
                        "INSERT OR REPLACE INTO engine_meta (key, value) VALUES (?, '1')", (alone,)
                    )
                conn.execute(
                    "UPDATE engine_episodes SET monitored = 0"
                    " WHERE series_id = ? AND season_number = ?",
                    (series_id, season),
                )
            conn.execute(
                "INSERT OR IGNORE INTO engine_seasons (series_id, season_number) VALUES (?, ?)",
                (series_id, season),
            )
            conn.execute(
                "UPDATE engine_seasons SET monitored = 1 WHERE series_id = ? AND season_number = ?",
                (series_id, season),
            )
            if for_season:
                conn.execute(_EPISODE_FILES + _HERE_AND_OFF + ")", (1, series_id, season))
                conn.execute(
                    "UPDATE engine_episodes SET monitored = 1 WHERE " + _HERE_AND_OFF,
                    (series_id, season),
                )
        conn.execute(f"UPDATE engine_episodes SET monitored = 1 WHERE id IN ({marks})", chosen)
        conn.executemany(_EPISODE_FILES + "id = ?)", [(0, episode) for episode in chosen])
        if copies:
            conn.execute(
                _EPISODE_FILES + _BESIDE.format(chosen=marks),
                (0, STOPPED, *chosen, STOPPED, TRIED_ANOTHER, *chosen),
            )
        conn.execute("UPDATE engine_series SET monitored = 1 WHERE id = ?", (series_id,))
        return []
