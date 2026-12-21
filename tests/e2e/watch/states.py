"""The states the stand-in app can be put in, each one call: the made-up library (library.py),
written through the app's own write paths, then what the state adds.

Runs inside the stand-in server (server.py). Every state starts again from nothing: the
library's rows, settings, notices and the fakes' answers are all rewritten, so states can be
switched in any order on one running app.
"""

from __future__ import annotations

import json
import os
import secrets
import sqlite3
import threading
import zlib
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from tests.e2e.watch import library as lib
from tests.e2e.watch.library import GB

PLEX = "http://plex.test:32400"
RADARR = "http://radarr.test:7878"
SONARR = "http://sonarr.test:8989"

STATES = (
    "usual",
    "making_room",
    "stopped",
    "waiting",
    "searching",  # a film bob asked for, looked for 20 times, and two films on Radarr's calendar
    "limit",
    "limit_allowed",
    "untrusted",
    "trial",  # an old value, saved by an earlier version: reads as off
    "off",
    "no_arr",
    "upgrade",
    "fresh",  # no account yet: the first-visit setup, its code printed in the log
    "fresh_closed",  # ... after its 30 minutes have run out
    "fresh_spent",  # ... after 1000 wrong tries, spread over addresses
    "setup_partial",  # amy has Plex and libraries; apps and email are skipped
    "ai_anthropic",  # keys for OpenAI and Claude, Claude in use, and this month's calls of both
    "mail",
    "no_mail",
    "ai_budget_near",  # this month's AI spending at 85% of its cap: admins are warned
    "picks",  # amy's own picks, some made since her last visit, and an older shared batch
    "picks_pool",  # ... and older ones, 44 in all over four batches: the row shows the newest 40
    "home",  # as picks, amy part way through films, some left long ago, an ask come in, two on their way
    "taste",  # Claude keyed as in ai_anthropic; amy has a taste portrait and a note, bob none
    "taste_updating",  # ... and a new one of amy's being made from a note she just wrote
    "taste_held",  # ... and a note of amy's that waits for its update until the hour is up
    "taste_moved",  # ... a scan's, an hour ago, over one with other shares she last looked over
    "taste_old",  # ... kept before styles had their anchors found, so it has no posters yet
)
#: The states with amy's taste portrait.
TASTE = ("taste", "taste_updating", "taste_held", "taste_moved", "taste_old")
#: The states of an install with no account: set only at start, as nobody exists to sign in.
FRESH = ("fresh", "fresh_closed", "fresh_spent")
#: The setup code the stand-in prints at the start of a fresh state.
SETUP_CODE = "K7QM3XB9"
DOWNLOAD_STEPS = ("queued", "downloading", "ready")
# Seconds after the state is applied that each making-room step lands, when played by itself.
MAKING_ROOM_EVERY = 2.0
# Episodes in every season.
EPISODES = 8
# Radarr's and Sonarr's ids of evicted titles the library no longer has start here.
_EVICTED_ARR_ID = 300

# The rows a state owns; wiped before each state. Children before the rows they point at.
_TABLES = (
    "pending_unmonitors",
    "scheduled_actions",
    "kept_shows",
    "copy_checks",
    "watch_progress",
    "pruned_progress",
    "pruned_watches",
    "deleted_media",
    "eviction_facts",
    "audit_log",
    "eviction_days",
    "eviction_notices",
    "eviction_meta",
    "download_notifications",
    "user_download_requests",
    "media_items",
    "ai_usage",
    "ai_budget_seen",
    "ai_budget_mails",
    # What the app learned of each person as the last state was used: left, it is the taste
    # the AI makes search phrases from, so a state with a provider keyed would ask it.
    "plex_plays",
    "played_titles",
    "user_seen_titles",
    "user_ratings",
    "user_searches",
    "user_ai_phrases",
    "user_ai_answers",
    "user_ai_runs",
    "recommended_spotlights",
    "recommended_visits",
    "taste_portraits",
    "taste_portrait_runs",
    "user_style_choices",
    "user_taste_chat",
    "user_pick_opens",
    "user_picks",
    "suggestions",
    "arr_search_throttle",
    "arr_searching_since",
)


def _at(text: str) -> datetime:
    at = datetime.fromisoformat(text if "T" in text else f"{text}T12:00:00")
    return at.replace(tzinfo=UTC) if at.tzinfo is None else at


@dataclass
class World:
    """What the stand-in's fakes answer and its clock reads; the server keeps one.

    ``disks`` is each library folder's ``(total, free)`` in bytes, or why it cannot be
    trusted. ``arr`` is what Radarr and Sonarr answer, None for a service not set up.
    """

    disks: dict[str, tuple[int, int] | str] = field(default_factory=dict)
    arr: dict[str, dict[str, list[dict[str, Any]]] | None] = field(default_factory=dict)
    steps: list[Callable[[sqlite3.Connection], str]] = field(default_factory=list)
    #: (title, person) of each Plex session playing now
    playing: list[tuple[str, str]] = field(default_factory=list)
    #: the Plex key of each evicted title that has come back since the state began
    returned: set[str] = field(default_factory=set)
    #: how plex.tv answers a sign-in: "approve", or "no_server" for an account that owns none
    plex_tv: str = "approve"
    #: how many times the PIN has been asked about since it was made
    pin_polls: int = 0
    state: str = ""
    _base: datetime = field(default_factory=lambda: _at(lib.NOW))
    _started: datetime = field(default_factory=lambda: datetime.now(UTC))
    _pinned: threading.local = field(default_factory=threading.local)

    def now(self) -> datetime:
        """The app's clock: pinned while a past event is written, else running on from the
        state's start."""
        pinned = getattr(self._pinned, "at", None)
        return pinned or self._base + (datetime.now(UTC) - self._started)

    def free_more(self, disk: str, delta: int) -> None:
        reading = self.disks[disk]
        if isinstance(reading, str):
            raise ValueError(f"{disk} cannot be read in state {self.state}")
        self.disks[disk] = (reading[0], reading[1] + delta)

    def start_clock(self, at: str) -> None:
        self._base, self._started = _at(at), datetime.now(UTC)

    @contextmanager
    def at(self, when: str | datetime) -> Iterator[None]:
        self._pinned.at = _at(when) if isinstance(when, str) else when
        try:
            yield
        finally:
            self._pinned.at = None


# --- ids: stable, so a test can name a title's page -------------------------------------------


def movie_key(i: int) -> str:
    return str(1000 + i)


def show_key(j: int) -> str:
    return str(3000 + j)


def back_show_key(show: str) -> str:
    """The Plex key of *show* once a season of it is back: the library's own, or, for a show the
    library holds none of (every season evicted), one made up after the library's."""
    j = next((j for j, s in enumerate(lib.SHOWS) if s.title == show), None)
    if j is not None:
        return show_key(j)
    gone = sorted({e.show for e in lib.EVICTIONS if e.show} - {s.title for s in lib.SHOWS})
    return str(3500 + gone.index(show))


def evicted_key(k: int) -> str:
    """The id the library had for the *k*-th eviction's title: a number, as Plex's keys are."""
    return str(60000 + k)


def season_key(j: int, n: int) -> str:
    return str(4000 + j * 10 + n)


def _season_title(n: int) -> str:
    return f"Season {n}"


def keys() -> dict[str, str]:
    """Each title's Plex rating key by name: a movie's, a show's, and ``<show> · Season N``."""
    out = {m.title: movie_key(i) for i, m in enumerate(lib.MOVIES)}
    for j, s in enumerate(lib.SHOWS):
        out[s.title] = show_key(j)
        for n in s.seasons:
            out[f"{s.title} · {_season_title(n)}"] = season_key(j, n)
    return out


# --- the library ------------------------------------------------------------------------------


def _insert_movie(conn: sqlite3.Connection, i: int, m: lib.Movie, added: str | None = None) -> None:
    key = movie_key(i)
    conn.execute(
        "INSERT INTO media_items (id, title, media_type, plex_library_id, plex_rating_key,"
        " radarr_id, added_at, file_path, file_size_bytes, last_watched_at, tmdb_id, year,"
        " first_listed_at) VALUES (?, ?, 'movie', 1, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            key,
            m.title,
            key,
            100 + i,
            _at(added or m.added).isoformat(),
            f"{lib.MOVIES_DISK}/{m.title} ({m.year})/{m.title} ({m.year}).mkv",
            int(m.gb * GB),
            _at(m.watched).isoformat() if m.watched else None,
            5000 + i,
            m.year,
            _at(added or m.added).isoformat(),
        ),
    )


def _insert_season(
    conn: sqlite3.Connection,
    j: int,
    s: lib.Show,
    n: int,
    added: str | None = None,
    gb: float | None = None,
) -> None:
    """A season's row, under its show's title as the scan writes it."""
    key = season_key(j, n)
    lib_id = 3 if s.anime else 2
    conn.execute(
        "INSERT INTO media_items (id, title, media_type, show_title, season_number,"
        " plex_library_id, plex_rating_key, show_rating_key, sonarr_id, added_at, file_path,"
        " file_size_bytes, last_watched_at, tvdb_id, year, episode_count, first_listed_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 8, ?)",
        (
            key,
            s.title,
            "anime_season" if s.anime else "tv_season",
            s.title,
            n,
            lib_id,
            key,
            show_key(j),
            200 + j,
            _at(added or s.added).isoformat(),
            f"{lib.TV_DISK}/{s.title}/Season {n:02d}",
            int((gb or s.seasons[n]) * GB),
            _at(s.watched).isoformat() if s.watched else None,
            7000 + j,
            s.year,
            _at(added or s.added).isoformat(),
        ),
    )


def _keep(conn: sqlite3.Connection, world: World, media_id: str) -> None:
    # It opens its own transaction.
    conn.commit()
    kept_at = "2026-10-01T09:00:00+00:00"
    with world.at(kept_at):
        _apply_keep(conn, media_id, kept_at)


def _apply_keep(conn: sqlite3.Connection, media_id: str, kept_at: str) -> None:
    from mediaman.web.repository.library_api import apply_keep_in_tx

    apply_keep_in_tx(
        conn,
        media_id=media_id,
        action="protected_forever",
        execute_at=None,
        now_iso=kept_at,
        snooze_label="forever",
        new_token=secrets.token_urlsafe(16),
        audit_detail="Kept forever",
        actor="amy",
    )


def _copy_check(
    conn: sqlite3.Connection, media_id: str, reason: str | None, day: str = lib.TODAY
) -> None:
    from mediaman.domain.eviction.copies import CopyResult, _save

    # Checked this morning, so fresh for the week a check lasts.
    _save(conn, media_id, CopyResult(reason is None, reason), _at(f"{day}T06:00:00"))  # type: ignore[arg-type]


def evicted_ids(e: lib.Eviction) -> tuple[int | None, int | None]:
    """The TMDB id of an evicted film, or the TVDB id of an evicted season's show: the library's
    where it still has the title, so a download of it again is matched to the eviction."""
    if e.show is None:
        i = next((i for i, m in enumerate(lib.MOVIES) if m.title == e.title), None)
        if i is not None:
            return 5000 + i, None
        return 6000 + next(k for k, x in enumerate(lib.EVICTIONS) if x.title == e.title), None
    j = next((j for j, s in enumerate(lib.SHOWS) if s.title == e.show), None)
    if j is not None:
        return None, 7000 + j
    return None, 7500 + next(k for k, x in enumerate(lib.EVICTIONS) if x.show == e.show)


def title_ids(title: str) -> tuple[int | None, int | None]:
    """The TMDB id of a film, or the TVDB id of ``<show> · Season N``'s show, by name: the
    library's, an evicted title's, or one made up for a title it has never had."""
    evicted = next(
        (
            e
            for e in lib.EVICTIONS
            if (e.title if e.show is None else f"{e.show} · {e.title}") == title
        ),
        None,
    )
    if evicted:
        return evicted_ids(evicted)
    show, _, season = title.partition(" · Season ")
    made_up = zlib.crc32(show.encode()) % 900
    if season:
        j = next((j for j, s in enumerate(lib.SHOWS) if s.title == show), None)
        return None, 7000 + j if j is not None else 8000 + made_up
    i = next((i for i, m in enumerate(lib.MOVIES) if m.title == title), None)
    return (5000 + i if i is not None else 9000 + made_up), None


def _evict(conn: sqlite3.Connection, world: World, e: lib.Eviction, media_id: str) -> None:
    """Book an eviction the way the deletion pass books one the evictor lined up."""
    from mediaman.shared.audit import log_audit
    from mediaman.shared.deleted_media import record_deleted_media

    tmdb, tvdb = evicted_ids(e)
    anime = any(x.anime for x in lib.SHOWS if x.title == e.show)
    if e.show is None:
        path = f"{lib.MOVIES_DISK}/{e.title}/{e.title}.mkv"
    else:
        path = f"{lib.TV_DISK}/{e.show}/Season {e.season:02d}"
    # What the scan set aside when Plex stopped listing the title: who watched it and when.
    conn.execute(
        "INSERT INTO pruned_watches (media_item_id, file_path, season_number, show_title, tmdb_id,"
        " tvdb_id, last_watched_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (media_id, path, e.season, e.show, tmdb, tvdb, _at(e.watched).isoformat()),
    )
    conn.execute(
        "INSERT INTO pruned_progress (username, rating_key, media_item_id, position_s, duration_s,"
        " watched, credited_at, updated_at, file_path, pruned_at) VALUES"
        " ('bob', ?, ?, 3600, 3600, 1, ?, ?, ?, ?)",
        (
            media_id,
            media_id,
            _at(e.watched).isoformat(),
            _at(e.watched).isoformat(),
            path,
            _at(e.at).isoformat(),
        ),
    )
    _copy_check(conn, media_id, None, "2026-12-10")
    with world.at(e.at):
        audit_id = log_audit(conn, media_id, "evicted", e.detail, space_bytes=int(e.gb * GB))
    if e.detail.startswith("keep_free:") and e.keep_free_recorded:
        from mediaman.domain.eviction import run

        disk = e.detail.partition(":")[2]
        run._record_facts(conn, audit_id, disk, None, None, lib.KEEP_FREE_GB * GB)
    # The deletion pass keeps the library row's title: a season's is its show's.
    record_deleted_media(
        conn,
        audit_id,
        media_type="movie" if e.show is None else "anime_season" if anime else "tv_season",
        tmdb_id=tmdb,
        tvdb_id=tvdb,
        season_number=e.season,
        title=e.show or e.title,
    )


def _seed_library(conn: sqlite3.Connection, world: World) -> None:
    from mediaman.shared.audit import log_audit
    from mediaman.shared.deleted_media import record_deleted_media
    from mediaman.web.repository.library_api import record_redownload

    for i, m in enumerate(lib.MOVIES):
        _insert_movie(conn, i, m)
        if m.status == "kept":
            _keep(conn, world, movie_key(i))
        elif m.status in ("none_found", "hand_picked", "not_in_arr"):
            _copy_check(conn, movie_key(i), m.status)
        else:
            _copy_check(conn, movie_key(i), None)
    for j, s in enumerate(lib.SHOWS):
        for n in s.seasons:
            _insert_season(conn, j, s, n)
            if s.status == "kept":
                _keep(conn, world, season_key(j, n))
            else:
                _copy_check(conn, season_key(j, n), s.stuck.get(n))
    for k, e in enumerate(lib.EVICTIONS):
        _evict(conn, world, e, evicted_key(k))
    for title, at in lib.CAME_BACK.items():
        i = next(i for i, m in enumerate(lib.MOVIES) if m.title == title)
        with world.at(at):
            record_redownload(
                conn,
                audit_id=f"tmdb:{5000 + i}",
                audit_detail=f"Re-downloaded '{title}' by amy",
                actor="amy",
                email=None,
                title=title,
                media_type="movie",
                service="radarr",
                tmdb_id=5000 + i,
            )
    for k, (title, gb, at) in enumerate(lib.DELETIONS):
        with world.at(at):
            audit_id = log_audit(
                conn,
                str(61000 + k),
                "deleted",
                f"Deleted '{title}' by amy [rk:{8000 + k}]",
                space_bytes=int(gb * GB),
                actor="amy",
            )
        record_deleted_media(
            conn,
            audit_id,
            media_type="movie",
            tmdb_id=9500 + k,
            tvdb_id=None,
            season_number=None,
            title=title,
        )
    with world.at(lib.UPGRADE_AT):
        log_audit(conn, "_upgrade", "deletions_called_off", str(lib.UPGRADE_CALLED_OFF))
    at, position, duration = lib.LANTERN_KEEPERS_PLACE
    lantern = next(k for k, e in enumerate(lib.EVICTIONS) if e.title == "The Lantern Keepers")
    conn.execute(
        "INSERT INTO pruned_progress (username, rating_key, media_item_id, position_s, duration_s,"
        " watched, updated_at, file_path, pruned_at, tmdb_id, tvdb_id) VALUES"
        " ('amy', '1999', ?, ?, ?, 0, ?, ?, ?, ?, ?)",
        (
            evicted_key(lantern),
            position,
            duration,
            _at(at).isoformat(),
            f"{lib.MOVIES_DISK}/The Lantern Keepers/The Lantern Keepers.mkv",
            _at(lib.EVICTIONS[lantern].at).isoformat(),
            *evicted_ids(lib.EVICTIONS[lantern]),
        ),
    )
    at, episode, position, duration = lib.LONG_COAST_PLACE
    coast = next(k for k, e in enumerate(lib.EVICTIONS) if e.show == "The Long Coast")
    season = f"{lib.TV_DISK}/The Long Coast/Season 02"
    conn.execute(
        "INSERT INTO pruned_progress (username, rating_key, media_item_id, position_s, duration_s,"
        " watched, updated_at, file_path, season_number, episode_path, episode_number,"
        " pruned_at, tmdb_id, tvdb_id) VALUES ('amy', '1998', ?, ?, ?, 0, ?, ?, 2, ?, ?, ?, ?, ?)",
        (
            evicted_key(coast),
            position,
            duration,
            _at(at).isoformat(),
            season,
            f"{season}/Episode {episode:02d}.mkv",
            episode,
            _at(lib.EVICTIONS[coast].at).isoformat(),
            *evicted_ids(lib.EVICTIONS[coast]),
        ),
    )
    conn.executemany(
        "INSERT INTO eviction_meta (key, value) VALUES (?, ?)",
        [("upgrade_done", "1"), ("upgrade_notice", "seen")],
    )


def _set(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO settings (key, value, encrypted, updated_at) VALUES (?, ?, 0, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value, encrypted = 0",
        (key, value, lib.NOW),
    )


def _set_secret(conn: sqlite3.Connection, key: str, value: str, secret_key: str) -> None:
    from mediaman.platform.crypto import encrypt_value

    conn.execute(
        "INSERT INTO settings (key, value, encrypted, updated_at) VALUES (?, ?, 1, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value, encrypted = 1",
        (key, encrypt_value(value, secret_key, conn=conn, aad=key.encode()), lib.NOW),
    )


def _settings(conn: sqlite3.Connection, secret_key: str, *, arr: bool) -> None:
    import json

    _set(conn, "plex_url", PLEX)
    _set(conn, "plex_libraries", json.dumps(list(lib.LIBRARIES)))
    _set(
        conn,
        "disk_thresholds",
        json.dumps({k: {"path": folder} for k, (_, _, folder) in lib.LIBRARIES.items()}),
    )
    _set(conn, "eviction_mode", "on")
    _set(conn, "keep_free_gb", str(lib.KEEP_FREE_GB))
    _set(conn, "daily_limit_gb", str(lib.DAILY_LIMIT_GB))
    _set(conn, "daily_limit_on", "true")
    _set(conn, "evict_only_recoverable", "true")
    _set_secret(conn, "plex_token", "plex-e2e", secret_key)
    _set_secret(conn, "tmdb_read_token", "tmdb-e2e", secret_key)
    conn.execute(
        "DELETE FROM settings WHERE key IN"
        " ('radarr_url', 'radarr_api_key', 'sonarr_url', 'sonarr_api_key')"
        " OR key LIKE 'openai%' OR key LIKE 'anthropic%' OR key LIKE 'ai\\_%' ESCAPE '\\'"
    )
    if arr:
        _set(conn, "radarr_url", RADARR)
        _set(conn, "sonarr_url", SONARR)
        _set_secret(conn, "radarr_api_key", "radarr-e2e", secret_key)
        _set_secret(conn, "sonarr_api_key", "sonarr-e2e", secret_key)


def _season_row(n: int, *, held: bool) -> dict[str, Any]:
    """A Sonarr season: all its episodes on disk, or, *held* False, left unmonitored with none
    as the deletion pass leaves an evicted one."""
    have = EPISODES if held else 0
    return {
        "seasonNumber": n,
        "monitored": held,
        "statistics": {
            "episodeFileCount": have,
            "episodeCount": have,
            "totalEpisodeCount": EPISODES,
        },
    }


def _arr_lists() -> dict[str, dict[str, list[dict[str, Any]]] | None]:
    """What Radarr and Sonarr hold: the library, and each evicted film and season, its files
    gone and unmonitored, as the deletion pass leaves it."""
    movies = [
        {
            "id": 100 + i,
            "title": m.title,
            "year": m.year,
            "tmdbId": 5000 + i,
            "hasFile": True,
            "monitored": True,
            "titleSlug": f"movie-{i}",
            "added": _at(m.added).isoformat(),
        }
        for i, m in enumerate(lib.MOVIES)
    ]
    series = [
        {
            "id": 200 + j,
            "title": s.title,
            "year": s.year,
            "tvdbId": 7000 + j,
            "tmdbId": show_tmdb(7000 + j),
            "monitored": True,
            "titleSlug": f"show-{j}",
            "seasons": [_season_row(n, held=True) for n in s.seasons],
            "statistics": {
                "episodeFileCount": EPISODES * len(s.seasons),
                "episodeCount": EPISODES * len(s.seasons),
            },
        }
        for j, s in enumerate(lib.SHOWS)
    ]
    by_tvdb = {row["tvdbId"]: row for row in series}
    for k, e in enumerate(lib.EVICTIONS):
        tmdb, tvdb = evicted_ids(e)
        if e.show is None:
            if tmdb is not None and not any(m["tmdbId"] == tmdb for m in movies):
                movies.append(
                    {
                        "id": _EVICTED_ARR_ID + k,
                        "title": e.title,
                        "year": 2019,
                        "tmdbId": tmdb,
                        "hasFile": False,
                        "monitored": False,
                        "titleSlug": f"evicted-{k}",
                        "added": "2020-01-01T00:00:00+00:00",
                    }
                )
            continue
        assert tvdb is not None and e.season is not None
        row = by_tvdb.get(tvdb)
        if row is None:
            row = by_tvdb[tvdb] = {
                "id": _EVICTED_ARR_ID + k,
                "title": e.show,
                "year": 2018,
                "tvdbId": tvdb,
                "tmdbId": show_tmdb(tvdb),
                "monitored": True,
                "titleSlug": f"evicted-{k}",
                "seasons": [],
                "statistics": {"episodeFileCount": 0, "episodeCount": 0},
            }
            series.append(row)
        if not any(x["seasonNumber"] == e.season for x in row["seasons"]):
            row["seasons"].append(_season_row(e.season, held=False))
            row["seasons"].sort(key=lambda x: x["seasonNumber"])
    profiles = [{"id": 1, "name": "Any"}]
    return {
        "radarr": {
            "queue": [],
            "movie": movies,
            "rootfolder": [{"id": 1, "path": lib.MOVIES_DISK}],
            "qualityprofile": profiles,
        },
        "sonarr": {
            "queue": [],
            "series": series,
            "rootfolder": [{"id": 1, "path": lib.TV_DISK}],
            "qualityprofile": profiles,
        },
    }


# --- the library a person brings in at setup -------------------------------------------------

#: The Sonarr and Radarr a first run is pointed at: their own hosts, so the library each holds
#: stays apart from the stand-in's. Each holds a show and two films, made up.
IMPORT_SONARR = "http://lib-sonarr.test:8989"
IMPORT_RADARR = "http://lib-radarr.test:7878"
#: Where each keeps its titles, under the app's data folder; a test makes the folders or not.
#: Where Plex says the Films library's files are, under the app's data folder.
PLEX_FILMS = "e2e-roots/plex-films"
IMPORT_ROOTS = {"sonarr": "e2e-roots/shows", "radarr": "e2e-roots/films"}


def _profile(name: str, *qualities: str) -> dict[str, Any]:
    """A quality profile allowing *qualities*; the last is its cutoff."""
    items = [
        {"quality": {"id": 1 + n, "name": q}, "allowed": True} for n, q in enumerate(qualities)
    ]
    return {"id": 1, "name": name, "upgradeAllowed": True, "cutoff": len(qualities), "items": items}


def import_arr(app: str, data_dir: str, path: str) -> Any:
    """What the first-run Sonarr or Radarr answers at *path* (below /api/v3/), or None for a
    path it does not have. A show with one episode on disk and one still to find; a film on
    disk and a film still to find."""
    root = f"{data_dir}/{IMPORT_ROOTS[app]}"
    added = "2024-03-01T10:00:00Z"
    if path == "qualityprofile":
        names = ("WEBDL-1080p", "Bluray-1080p")
        return [_profile("Full HD", *names)]
    if path == "rootfolder":
        return [{"id": 1, "path": root}]
    if path == "blocklist":
        return {"page": 1, "pageSize": 1000, "totalRecords": 0, "records": []}
    if app == "sonarr":
        if path == "series":
            return [
                {
                    "id": 31,
                    "title": "Lantern Harbour",
                    "year": 2021,
                    "tvdbId": 810031,
                    "tmdbId": 910031,
                    "monitored": True,
                    "added": added,
                    "path": f"{root}/Lantern Harbour",
                    "rootFolderPath": root,
                    "qualityProfileId": 1,
                    "seriesType": "standard",
                    "seasons": [{"seasonNumber": 1, "monitored": True}],
                }
            ]
        if path == "episode":
            return [
                {
                    "id": 301,
                    "seriesId": 31,
                    "seasonNumber": 1,
                    "episodeNumber": number,
                    "title": f"Episode {number}",
                    "monitored": True,
                    "airDateUtc": f"2021-06-0{number}T20:00:00Z",
                    "episodeFileId": 3001 if number == 1 else 0,
                }
                for number in (1, 2)
            ]
        if path == "episodefile":
            return [
                {
                    "id": 3001,
                    "seriesId": 31,
                    "relativePath": "Season 1/Lantern Harbour - S01E01.mkv",
                    "size": 900_000_000,
                    "dateAdded": added,
                    "quality": {"quality": {"name": "WEBDL-1080p"}, "revision": {"version": 1}},
                }
            ]
        return None
    if path == "movie":
        return [
            {
                "id": 41,
                "title": "Copper Kettle",
                "year": 2019,
                "tmdbId": 920041,
                "monitored": True,
                "hasFile": True,
                "movieFileId": 4001,
                "added": added,
                "path": f"{root}/Copper Kettle (2019)",
                "rootFolderPath": root,
                "qualityProfileId": 1,
            },
            {
                "id": 42,
                "title": "Glass Orchard",
                "year": 2022,
                "tmdbId": 920042,
                "monitored": True,
                "hasFile": False,
                "added": added,
                "path": f"{root}/Glass Orchard (2022)",
                "rootFolderPath": root,
                "qualityProfileId": 1,
            },
        ]
    if path == "moviefile":
        return [
            {
                "id": 4001,
                "movieId": 41,
                "relativePath": "Copper Kettle (2019).mkv",
                "size": 4_000_000_000,
                "dateAdded": added,
                "quality": {"quality": {"name": "Bluray-1080p"}, "revision": {"version": 1}},
            }
        ]
    return None


# --- queue rows -------------------------------------------------------------------------------


def _queue_row(title: str, size_gb: float, done: float, *, qid: int) -> dict[str, Any]:
    """A Radarr queue row for a film, or a Sonarr one for ``<show> · Season N``."""
    size = int(size_gb * GB)
    row: dict[str, Any] = {
        "id": qid,
        "title": f"{title}.2160p.WEB-DL",
        "size": size,
        "sizeleft": int(size * (1 - done)),
        "timeleft": "00:00:00" if done >= 1 else "00:12:00",
        "status": "downloading" if done > 0 else "queued",
        "trackedDownloadState": "downloading",
        "trackedDownloadStatus": "ok",
        "downloadId": f"e2e-{qid}",
    }
    show, _, season = title.partition(" · Season ")
    tmdb, tvdb = title_ids(title)
    if season:
        sid = _arr_id(show, series=True) or 290 + qid
        row.update(
            seriesId=sid,
            seasonNumber=int(season),
            series={"id": sid, "title": show, "tvdbId": tvdb, "tmdbId": show_tmdb(tvdb)},
            episode={"seasonNumber": int(season), "episodeNumber": 1, "title": "Episode 1"},
        )
    else:
        mid = _arr_id(title, series=False) or 190 + qid
        row.update(
            movieId=mid,
            movie={"id": mid, "title": title, "tmdbId": tmdb, "hasFile": False},
        )
    return row


def _arr_id(title: str, *, series: bool) -> int | None:
    """Radarr's id of the film *title*, or Sonarr's of the show; None for one neither holds."""
    if series:
        j = next((j for j, s in enumerate(lib.SHOWS) if s.title == title), None)
        if j is not None:
            return 200 + j
        k = next((k for k, e in enumerate(lib.EVICTIONS) if e.show == title), None)
    else:
        i = next((i for i, m in enumerate(lib.MOVIES) if m.title == title), None)
        if i is not None:
            return 100 + i
        k = next(
            (k for k, e in enumerate(lib.EVICTIONS) if e.show is None and e.title == title), None
        )
    return None if k is None else _EVICTED_ARR_ID + k


def show_tmdb(tvdb_id: int) -> int:
    """The TMDB id of the show whose TVDB id is *tvdb_id*."""
    return 10000 + tvdb_id


def _asked_by_viewer(conn: sqlite3.Connection, world: World, row: dict[str, Any]) -> None:
    """Note bob, the viewer, as having asked for the download *row* is of."""
    from mediaman.domain.downloads import requested

    if "series" in row:
        requested.record(conn, "bob", "tv", row["series"]["tmdbId"], world.now())
    else:
        requested.record(conn, "bob", "movie", row["movie"]["tmdbId"], world.now())


def _service(title: str) -> str:
    return "sonarr" if " · Season " in title else "radarr"


def _put_queue(world: World, title: str, row: dict[str, Any] | None) -> None:
    arr = world.arr.get(_service(title))
    if arr is None:
        raise ValueError(f"{_service(title)} is not set up in state {world.state}")
    arr["queue"] = [r for r in arr["queue"] if not r["title"].startswith(f"{title}.")]
    if row is not None:
        arr["queue"].append(row)


# --- the states -------------------------------------------------------------------------------


def _notice(
    conn: sqlite3.Connection,
    world: World,
    disk: str,
    kind: str,
    detail: str | None,
    *,
    at: str,
    need_gb: float | None = None,
    for_title: str | None = None,
    action: str | None = None,
    held: str | None = None,
    free: int | None = None,
    evicted_title: str | None = None,
) -> None:
    """Write a disk's notice, and its History line, as the evictor does."""
    from mediaman.domain.eviction import run

    with world.at(at):
        before = run._notice(conn, disk)
        run._set_notice(
            conn,
            disk,
            kind,
            detail,
            need=None if need_gb is None else int(need_gb * GB),
            for_title=for_title,
            held=held,
            free=free,
        )
        if action:
            # A disk not trusted keeps its reason in the notice; its line says only "untrusted".
            audit_detail = kind if kind == "untrusted" else detail or kind
            run._audit_change(
                conn,
                disk,
                before,
                kind,
                detail,
                action,
                audit_detail,
                keep_free=lib.KEEP_FREE_GB * GB,
                evicted_title=evicted_title,
            )


def _room_for() -> tuple[str, int, int, str]:
    show, season, gb = lib.MAKING_ROOM_FOR
    landing = f"{show} · Season {season}"
    return show, season, gb, landing


def _evict_season(
    conn: sqlite3.Connection, world: World, k: int, *, rises: bool = True
) -> tuple[int, int]:
    """Evict the *k*-th season of today's making-room run, as the evictor does; with *rises*
    False the disk's free space stays as it was. The eviction's audit id, and its bytes."""
    from mediaman.domain.eviction import run

    _, _, gb, landing = _room_for()
    title, n = lib.MAKING_ROOM[k]
    j = next(j for j, s in enumerate(lib.SHOWS) if s.title == title)
    size = int(lib.SHOWS[j].seasons[n] * GB)
    at = _at(lib.MAKING_ROOM_AT) + timedelta(seconds=20 * (k + 1))
    e = lib.Eviction(_season_title(n), size / GB, at.isoformat(), f"for:{landing}", title, n)
    conn.execute("DELETE FROM copy_checks WHERE media_item_id = ?", (season_key(j, n),))
    conn.execute("DELETE FROM media_items WHERE id = ?", (season_key(j, n),))
    _evict(conn, world, e, season_key(j, n))
    audit_id = int(conn.execute("SELECT MAX(id) FROM audit_log").fetchone()[0])
    before = world.disks[lib.TV_DISK][1]  # type: ignore[index]
    run._record_facts(
        conn,
        audit_id,
        lib.TV_DISK,
        int(gb * GB),
        landing,
        lib.KEEP_FREE_GB * GB,
        before,
        before + size,
    )
    with world.at(at):
        run._count_evicted(conn, lib.TV_DISK, size, at)
    conn.commit()
    if rises:
        world.free_more(lib.TV_DISK, size)
    return audit_id, size


def _room_steps(world: World, first: int) -> list[Callable[[sqlite3.Connection], str]]:
    """The making-room run's steps from its *first* eviction on: each eviction, then the
    landing."""
    from mediaman.domain.eviction import run

    show, season, gb, landing = _room_for()
    start = _at(lib.MAKING_ROOM_AT)

    def evict(k: int) -> Callable[[sqlite3.Connection], str]:
        def go(conn: sqlite3.Connection) -> str:
            _evict_season(conn, world, k)
            freed = sum(
                lib.SHOWS[next(x for x, s in enumerate(lib.SHOWS) if s.title == t)].seasons[m]
                for t, m in lib.MAKING_ROOM[: k + 1]
            )
            with world.at(start + timedelta(seconds=20 * (k + 1))):
                run._set_notice(
                    conn,
                    lib.TV_DISK,
                    "making_room",
                    f"for:{landing}",
                    need=max(int((gb - freed) * GB), 0),
                    for_title=landing,
                )
            title, n = lib.MAKING_ROOM[k]
            return f"evicted {title} · Season {n}"

        return go

    def landed(conn: sqlite3.Connection) -> str:
        j = next(j for j, s in enumerate(lib.SHOWS) if s.title == show)
        at = start + timedelta(seconds=20 * (len(lib.MAKING_ROOM) + 1))
        with world.at(at):
            run._clear_notice(conn, lib.TV_DISK)
        _insert_season(conn, j, lib.SHOWS[j], season, added=at.isoformat(), gb=gb)
        _copy_check(conn, season_key(j, season), None)
        conn.commit()
        _put_queue(world, landing, None)
        world.free_more(lib.TV_DISK, -int(gb * GB))
        return f"{landing} landed"

    return [evict(k) for k in range(first, len(lib.MAKING_ROOM))] + [landed]


def _making_room(conn: sqlite3.Connection, world: World) -> None:
    _, _, gb, landing = _room_for()
    world.start_clock(lib.MAKING_ROOM_AT)
    row = _queue_row(landing, gb, 0.6, qid=50)
    _put_queue(world, landing, row)
    _asked_by_viewer(conn, world, row)
    _notice(
        conn,
        world,
        lib.TV_DISK,
        "making_room",
        f"for:{landing}",
        at=lib.MAKING_ROOM_AT,
        need_gb=gb,
        for_title=landing,
    )
    world.steps = _room_steps(world, 0)


def _stopped(conn: sqlite3.Connection, world: World) -> None:
    """Today's run evicted Dockside · Season 2, but /media/tv's free space did not rise, so
    eviction stopped there; Brightwater · Season 2 waits. Once an admin presses Check the disk
    again, the next step finds the space freed and the run goes on."""
    from mediaman.domain.eviction import run

    _, _, gb, landing = _room_for()
    world.start_clock(lib.MAKING_ROOM_AT)
    _put_queue(world, landing, _queue_row(landing, gb, 0.6, qid=50))
    free = world.disks[lib.TV_DISK]
    assert not isinstance(free, str)
    audit_id, size = _evict_season(conn, world, 0, rises=False)
    run._record_facts(
        conn, audit_id, lib.TV_DISK, int(gb * GB), landing, lib.KEEP_FREE_GB * GB, free[1], free[1]
    )
    conn.commit()
    title, n = lib.MAKING_ROOM[0]
    stopped_at = _at(lib.MAKING_ROOM_AT) + timedelta(seconds=25)
    # The evictor names a season as the rest of the app does: "Show · Season N".
    _notice(
        conn,
        world,
        lib.TV_DISK,
        "stopped",
        "no_rise",
        at=stopped_at.isoformat(),
        for_title=f"{title} · {_season_title(n)}",
        action="eviction_stopped",
        held=json.dumps([{"title": landing, "kind": "waiting", "need": int(gb * GB)}]),
        free=free[1],
        evicted_title=f"{title} · {_season_title(n)}",
    )
    # The space comes back while the notice stands, as when a recycle bin is emptied.
    run._free_now = lambda folder: world.disks[folder][1] + size  # type: ignore[index]
    rest = _room_steps(world, 1)

    def checked(conn: sqlite3.Connection) -> str:
        if run._notice(conn, lib.TV_DISK) is not None:
            world.steps.insert(0, checked)
            return f"stopped on {lib.TV_DISK} until the disk is checked again"
        world.free_more(lib.TV_DISK, size)
        with world.at(stopped_at + timedelta(minutes=5)):
            run._set_notice(
                conn,
                lib.TV_DISK,
                "making_room",
                f"for:{landing}",
                need=int(gb * GB) - size,
                for_title=landing,
            )
        return f"{title} · Season {n} freed its space; making room again"

    world.steps = [checked, *rest]


def _waiting(conn: sqlite3.Connection, world: World) -> None:
    title, gb = lib.WAITING
    # Every film on the disk is kept but the one that arrived today, so nothing there can go.
    for i, m in enumerate(lib.MOVIES):
        if m.status not in ("kept", "arrived_today"):
            _keep(conn, world, movie_key(i))
    row = _queue_row(title, gb, 1.0, qid=60)
    _put_queue(world, title, row)
    _asked_by_viewer(conn, world, row)
    free = lib.DISKS[lib.MOVIES_DISK][1]
    _notice(
        conn,
        world,
        lib.MOVIES_DISK,
        "waiting",
        f"for:{title}",
        at=f"{lib.TODAY}T09:30:00",
        need_gb=lib.KEEP_FREE_GB + gb - free,
        for_title=title,
        action="eviction_waiting",
    )


#: The film the ``searching`` state has Radarr look for, its TMDB id, and the two its calendar
#: has coming: (title, TMDB id, the day it can be had at home).
SEARCHED = ("Northern Reach", 5901)
CALENDAR = (("Copper Kettle", 5902, "2026-12-15"), ("Winter Orchard", 5903, "2027-01-08"))


def _searching(conn: sqlite3.Connection, world: World) -> None:
    title, tmdb = SEARCHED
    radarr = world.arr["radarr"]
    assert radarr is not None
    radarr["movie"].append(
        {
            "id": 290,
            "title": title,
            "year": 2026,
            "tmdbId": tmdb,
            "hasFile": False,
            "monitored": True,
            "isAvailable": True,
            "titleSlug": "northern-reach",
            "added": (world.now() - timedelta(days=3)).isoformat(),
        }
    )
    radarr["calendar"] = [
        {"title": name, "tmdbId": tmdb_id, "hasFile": False, "digitalRelease": f"{day}T00:00:00Z"}
        for name, tmdb_id, day in CALENDAR
    ]
    from mediaman.domain.downloads import requested

    requested.record(conn, "bob", "movie", tmdb, world.now())
    # Looked for two days, long enough for Abandon; last searched an hour ago by the wall clock,
    # which the search's countdown reads.
    conn.execute(
        "INSERT INTO arr_searching_since (key, since, last_seen) VALUES (?, ?, ?)",
        ("radarr:290", (world.now() - timedelta(days=2)).isoformat(), world.now().isoformat()),
    )
    conn.execute(
        "INSERT INTO arr_search_throttle (key, last_triggered_at, search_count) VALUES (?, ?, ?)",
        (f"radarr:{title}#{tmdb}", (datetime.now(UTC) - timedelta(hours=1)).isoformat(), 20),
    )


def _limit(conn: sqlite3.Connection, world: World) -> None:
    title, gb = lib.LIMIT
    landing = f"{title} · Season 1"
    _put_queue(world, landing, _queue_row(landing, gb, 0.3, qid=70))
    free = lib.DISKS[lib.TV_DISK][1]
    _notice(
        conn,
        world,
        lib.TV_DISK,
        "limit",
        f"for:{landing}",
        at=f"{lib.TODAY}T10:05:00",
        need_gb=lib.KEEP_FREE_GB + gb - free,
        for_title=landing,
        action="eviction_limit",
    )


def _limit_allowed(conn: sqlite3.Connection, world: World) -> None:
    from mediaman.domain.eviction.run import allow_more_today

    _limit(conn, world)
    with world.at(f"{lib.TODAY}T11:58:00"):
        allow_more_today(conn, lib.TV_DISK, world.now(), actor="amy")


def _untrusted(conn: sqlite3.Connection, world: World) -> None:
    reason = "the folder is empty"
    world.disks[lib.TV_DISK] = reason
    _notice(
        conn,
        world,
        lib.TV_DISK,
        "untrusted",
        reason,
        at=f"{lib.TODAY}T07:20:00",
        action="eviction_stopped",
    )


def _trial(conn: sqlite3.Connection, world: World) -> None:
    """A trial run saved by an earlier version, which now reads as off."""
    from mediaman.shared.audit import log_audit

    _set(conn, "eviction_mode", "trial")
    show, season, gb = lib.MAKING_ROOM_FOR
    for k, (title, n) in enumerate(lib.MAKING_ROOM):
        j = next(j for j, s in enumerate(lib.SHOWS) if s.title == title)
        with world.at(_at(lib.MAKING_ROOM_AT) + timedelta(seconds=k)):
            log_audit(
                conn,
                season_key(j, n),
                "evicted_trial",
                f"for:{show} · Season {season}",
                space_bytes=int(lib.SHOWS[j].seasons[n] * GB),
            )


def _off(conn: sqlite3.Connection, world: World) -> None:
    _set(conn, "eviction_mode", "off")


def _no_arr(conn: sqlite3.Connection, world: World) -> None:
    world.arr = {"radarr": None, "sonarr": None}
    _set(conn, "eviction_mode", "off")


def _upgrade(conn: sqlite3.Connection, world: World) -> None:
    conn.execute("UPDATE eviction_meta SET value = 'pending' WHERE key = 'upgrade_notice'")


def _setup_partial(conn: sqlite3.Connection, world: World) -> None:
    """Plex and the libraries are saved; apps and email were skipped, and the address is left.

    A new install, already checked at its first start, so it is not taken for an older one
    that finished setup before it was saved as finished.
    """
    conn.execute(
        "INSERT OR IGNORE INTO eviction_meta (key, value) VALUES ('setup_finished_checked', ?)",
        (lib.NOW,),
    )
    _set(conn, "setup_skipped", '["apps", "email"]')


def _ai_anthropic(conn: sqlite3.Connection, secret_key: str) -> None:
    """Both providers have a key (made up: the network is off); Claude answers, with Opus for picks."""
    _set_secret(conn, "openai_api_key", "sk-e2e-openai", secret_key)
    _set_secret(conn, "anthropic_api_key", "sk-ant-e2e", secret_key)
    _set(conn, "ai_provider", "anthropic")
    _set(conn, "anthropic_model", "claude-opus-5-5")
    conn.executemany(
        "INSERT INTO ai_usage (month, provider, calls, cost_usd) VALUES (?, ?, ?, ?)",
        [(lib.NOW[:7], "anthropic", 9, 0.96), (lib.NOW[:7], "openai", 5, 0.12)],
    )


#: amy's picks: the films and shows the library has let go, which it does not hold, with why.
_PICK_REASONS = (
    "A slow, sea-bound mystery with the same patient dread as the coastal stories you finish.",
    "Quiet ensemble drama, and you rated the last two of these highly.",
    "Its cast overlaps with three of the films you played this month.",
    "A warm, low-stakes story for the evenings you pick something gentle.",
    "Tense and tightly plotted, like the thrillers you watch in one go.",
    "Handsome period piece; you keep coming back to these.",
    "From the director of two films you loved.",
    "A small-town story with the dry humour of your recent favourites.",
    "Short, sharp and strange: you tend to finish these.",
    "A sweeping family saga across three decades.",
    "Light on its feet, and the reviews call it a crowd-pleaser.",
    "Moody, rain-soaked crime, the kind you play late.",
    "Big-hearted animation that grown-ups rate as highly as kids.",
)


def _picks(conn: sqlite3.Connection, world: World) -> None:
    """amy has thirteen picks of 12 Dec, the first four made since her last visit, the evening
    before; an older batch of shared picks is under them."""
    titles: list[tuple[str, int, str]] = []
    for e in lib.EVICTIONS:
        tmdb, tvdb = evicted_ids(e)
        if e.show is None and tmdb is not None and tmdb >= 6000:
            titles.append(("movie", tmdb, e.title))
        elif (
            e.show is not None
            and tvdb is not None
            and tvdb >= 7500
            and all(t[2] != e.show for t in titles)
        ):
            titles.append(("tv", show_tmdb(tvdb), e.show))
    for n, ((kind, tmdb, title), reason) in enumerate(zip(titles, _PICK_REASONS, strict=True)):
        made = "2026-12-12T06:00:00+00:00" if n < 4 else "2026-12-11T06:00:00+00:00"
        conn.execute(
            "INSERT INTO user_picks (username, title, year, media_type, tmdb_id, description,"
            " reason, because_of, poster_url, backdrop_url, rating, rt_rating, imdb_rating,"
            " trailer_key, batch_id, created_at) VALUES"
            " ('amy', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '2026-12-12', ?)",
            (
                title,
                2019 if kind == "movie" else 2018,
                kind,
                tmdb,
                f"{title}: a story worth your evening.",
                reason,
                json.dumps(["Brass Sparrow"]),
                f"/poster-{kind}-{tmdb}.jpg",
                f"https://image.tmdb.org/t/p/original/backdrop-{kind}-{tmdb}.jpg",
                6.8 + (n % 5) / 5,
                f"{80 + n}%",
                f"{7.0 + (n % 4) / 5:.1f}",
                "dQw4w9WgXcQ",
                made,
            ),
        )
    for n, title in enumerate(("Paper Moons", "The Glass Coast", "Hollow Bells")):
        conn.execute(
            "INSERT INTO suggestions (title, year, media_type, category, tmdb_id, reason,"
            " poster_url, rating, batch_id, created_at) VALUES"
            " (?, 2017, 'movie', 'trending', ?, 'Popular this week.', ?, 7.1, '2026-12-05',"
            " '2026-12-05T06:00:00+00:00')",
            (title, 9500 + n, f"/poster-movie-{9500 + n}.jpg"),
        )
    conn.execute(
        "INSERT INTO recommended_visits (username, visited_at, previous_at) VALUES"
        " ('amy', '2026-12-11T20:00:00+00:00', '2026-12-10T20:00:00+00:00')"
    )


def _progress(
    conn: sqlite3.Connection,
    key: str,
    show: str | None,
    played: str,
    *,
    done: float,
    watched: bool = False,
) -> None:
    """amy has played *done* of the episode or film *key* (of the show *show*) by *played*."""
    conn.execute(
        "INSERT INTO watch_progress (username, rating_key, show_rating_key, position_s,"
        " duration_s, watched, updated_at, seen_at) VALUES ('amy', ?, ?, ?, ?, ?, ?, ?)",
        (
            key,
            show,
            done * 6000,
            6000.0,
            int(watched),
            _at(played).isoformat(),
            _at(played).isoformat() if watched else None,
        ),
    )


def _home(conn: sqlite3.Connection, world: World) -> None:
    """amy's picks as in picks; she played Midnight at the Orchard this morning, is part way
    through three more films, and asked for Quiet Engines, which came in yesterday, and for
    Tallow Hill and Marrow again, which are on their way. A film she only opened and a show she
    left a month ago are not up next."""
    _picks(conn, world)
    titles = keys()
    _progress(conn, titles["Midnight at the Orchard"], None, "2026-12-12T09:00:00", done=0.4)
    _progress(conn, titles["The Blue Hour"], None, "2026-12-10T21:00:00", done=0.15)
    _progress(conn, titles["Lowlands"], None, "2026-12-03T20:00:00", done=0.7)
    _progress(conn, titles["Orchard Hours"], None, "2026-11-30T20:00:00", done=0.85)
    _progress(conn, titles["Salt and Ember"], None, "2026-12-11T20:00:00", done=0.004)
    _progress(
        conn,
        titles["Dockside · Season 1"] + "02",
        titles["Dockside"],
        "2026-11-10T20:00:00",
        done=1,
        watched=True,
    )
    user = conn.execute("SELECT id FROM admin_users WHERE username = 'amy'").fetchone()[0]
    quiet = next(i for i, m in enumerate(lib.MOVIES) if m.title == "Quiet Engines")
    conn.execute(
        "INSERT INTO user_download_requests (user_id, media_type, tmdb_id, requested_at)"
        " VALUES (?, 'movie', ?, ?)",
        (user, 5000 + quiet, _at("2026-12-10T18:00:00").isoformat()),
    )
    # The row of what a person asked for reads the request the app keeps to tell them it came.
    conn.execute(
        "INSERT INTO download_notifications (email, title, media_type, tmdb_id, service,"
        " notified, created_at, username) VALUES ('', 'Quiet Engines', 'movie', ?, 'radarr', 1,"
        " ?, 'amy')",
        (5000 + quiet, _at("2026-12-10T18:00:00").isoformat()),
    )
    download(conn, world, "Tallow Hill", "queued")
    download(conn, world, "Marrow", "queued")
    download(conn, world, "Marrow", "downloading", 40)


_POOL_WORDS = (
    ("Quiet", "Northern", "Paper", "Silver", "Late", "Broken", "Golden", "Distant"),
    ("Harbour", "Signal", "Orchard", "Winter", "Lantern"),
)


def _picks_pool(conn: sqlite3.Connection, world: World) -> None:
    """As picks, with 31 more of amy's own from three earlier batches, 9 Dec back to 3 Dec:
    44 in all, so the row holds its most, the newest 40."""
    _picks(conn, world)
    names = [f"The {a} {b}" for b in _POOL_WORDS[1] for a in _POOL_WORDS[0]]
    for n in range(31):
        day = 9 - 3 * (n // 11)
        kind = "movie" if n % 3 else "tv"
        tmdb = 9700 + n
        conn.execute(
            "INSERT INTO user_picks (username, title, year, media_type, tmdb_id, description,"
            " reason, because_of, poster_url, rating, batch_id, created_at) VALUES"
            " ('amy', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                names[n],
                2010 + n % 14,
                kind,
                tmdb,
                f"{names[n]}: a story worth your evening.",
                _PICK_REASONS[n % len(_PICK_REASONS)],
                json.dumps(["Brass Sparrow"]),
                f"/poster-{kind}-{tmdb}.jpg",
                6.5 + (n % 6) / 5,
                f"2026-12-{day:02}",
                f"2026-12-{day:02}T06:00:00+00:00",
            ),
        )


def _mail_setup(conn: sqlite3.Connection, secret_key: str, *, on: bool) -> None:
    """Mail set up or not, nobody with an address or choices, and the add-your-email prompt
    unanswered; the state adds what it shows. With mail the site's address is the stand-in's own,
    so a mailed link opens it."""
    conn.execute(
        "DELETE FROM settings WHERE key IN ('mail_provider', 'mailgun_domain', 'mailgun_api_key',"
        " 'mailgun_from_address', 'base_url')"
    )
    if on:
        _set(conn, "base_url", f"http://127.0.0.1:{os.environ['MEDIAMAN_PORT']}")
        _set(conn, "mail_provider", "mailgun")
        _set(conn, "mailgun_domain", "mg.example.test")
        _set(conn, "mailgun_from_address", "mediaman@mg.example.test")
        _set_secret(conn, "mailgun_api_key", "key-e2e", secret_key)
    conn.execute(
        "UPDATE admin_users SET email = NULL, notify_weekly = NULL, notify_ready = 1,"
        " notify_updates = 1, pending_email = NULL, pending_email_at = NULL,"
        " pending_email_nonce = NULL"
    )
    conn.execute("UPDATE admin_sessions SET email_prompt_done = 0")


def _email(conn: sqlite3.Connection, person: str, address: str) -> None:
    conn.execute("UPDATE admin_users SET email = ? WHERE username = ?", (address, person))


def _mail(conn: sqlite3.Connection, world: World) -> None:
    from mediaman.domain.mail.choices import set_choices

    _email(conn, "amy", "amy@example.test")
    _email(conn, "bob", "bob@example.test")
    set_choices(conn, "amy", weekly=True, ready=True, updates=False)
    set_choices(conn, "bob", weekly=False, ready=True, updates=True)
    conn.execute(
        "INSERT INTO download_notifications"
        " (email, title, media_type, tmdb_id, service, notified, created_at, username)"
        " VALUES ('bob@example.test', 'Paper Lanterns', 'movie', 5001, 'radarr', 0, ?, 'bob')",
        (lib.NOW,),
    )


def _no_mail(conn: sqlite3.Connection, world: World) -> None:
    _email(conn, "amy", "amy@example.test")


def _ai_budget_near(conn: sqlite3.Connection, world: World) -> None:
    conn.execute(
        "INSERT INTO ai_usage (month, provider, calls, cost_usd) VALUES (?, 'openai', 40, 170)",
        (lib.NOW[:7],),
    )


#: What the stand-in's model answers when a person's taste portrait is made again.
NEW_PORTRAIT: dict[str, Any] = {
    "lanes": [
        {
            "key": "slow-burn-coastal-drama",
            "name": "Quiet seafaring stories",
            "share": 60,
            "anchors": ["The Long Coast"],
            "loves": "Boats, weather and people who say little.",
        },
        {
            "key": "gentle-period-comedy",
            "name": "Gentle period comedy",
            "share": 40,
            "anchors": ["Bramble & Finch"],
            "loves": "Dry wit and warm ensembles.",
        },
    ],
    "offers": [
        {
            "key": "lantern-lit-mysteries",
            "name": "Lantern-lit mysteries",
            "anchors": ["Echoes of Aldermoor", "The Honest Forger"],
        },
        {
            "key": "night-crossings",
            "name": "Night crossings",
            "anchors": ["Quarter Past Midnight", "The Last Ferry to Orsay"],
        },
        {
            "key": "orchard-romance",
            "name": "Orchard-country romance",
            "anchors": ["Orchard Hours", "Midnight at the Orchard"],
        },
        {
            "key": "clockwork-capers",
            "name": "Clockwork capers",
            "anchors": ["The Clockmaker's Apprentice", "Copper Lane"],
        },
    ],
    "avoid": ["Horror of any kind"],
    "stretch": {"appetite": "low", "note": "Something calm from a coast you have not seen."},
    "summary": "You have gone off horror, and you love anything set at sea.",
}


def _found(*titles: str) -> list[dict[str, Any]]:
    """Anchors of a style as the fake TMDB knows them: a show by its name, else a film."""
    found = []
    for title in titles:
        if any(s.title == title for s in lib.SHOWS):
            kind, tmdb_id = "tv", show_tmdb(title_ids(f"{title} · Season 1")[1] or 0)
        else:
            kind, tmdb_id = "movie", title_ids(title)[0] or 0
        found.append(
            {
                "title": title,
                "tmdb_id": tmdb_id,
                "media_type": kind,
                "poster_path": f"/poster-{kind}-{tmdb_id}.jpg",
            }
        )
    return found


def _style(key: str, name: str, *anchors: str) -> dict[str, Any]:
    return {"key": key, "name": name, "anchors": list(anchors), "found": _found(*anchors)}


def _taste(conn: sqlite3.Connection, world: World) -> None:
    """amy's taste portrait, made two days ago from the two titles she played, with a note of
    her own, its styles' anchors found in TMDB, and styles offered to try; bob has played a
    little and has none yet."""
    portrait = {
        "lanes": [
            {
                **_style(
                    "slow-burn-coastal-drama",
                    "Slow-burn coastal drama",
                    "The Long Coast",
                    "Salt and Ember",
                ),
                "share": 45,
                "loves": "Weather-beaten places, long silences and families keeping secrets.",
            },
            {
                **_style(
                    "gentle-period-comedy",
                    "Gentle period comedy",
                    "Bramble & Finch",
                    "Fourteen Summers",
                ),
                "share": 30,
                "loves": "Dry wit, warm ensembles and stakes that stay small.",
            },
            {
                **_style("clever-heists", "Clever heists", "Brass Sparrow"),
                "share": 25,
                "loves": "Plans laid out with care, then watching them go wrong.",
            },
        ],
        "offers": [
            _style(
                "lantern-lit-mysteries",
                "Lantern-lit mysteries",
                "Echoes of Aldermoor",
                "The Honest Forger",
            ),
            _style(
                "night-crossings",
                "Night crossings",
                "Quarter Past Midnight",
                "The Last Ferry to Orsay",
            ),
            _style("orchard-romance", "Orchard-country romance", "Orchard Hours", "Silver Fathom"),
            _style(
                "clockwork-capers",
                "Clockwork capers",
                "The Clockmaker's Apprentice",
                "Copper Lane",
            ),
        ],
        "avoid": ["Gore and jump scares", "Long fantasy sagas"],
        "stretch": {
            "appetite": "some",
            "note": "Something slow from somewhere new would suit you, more than anything loud.",
        },
        "summary": (
            "You love stories that take their time: weathered coastlines, close families and "
            "quiet tension. When you want lighter, you reach for warm, dry comedy, and now and "
            "then a heist done with care."
        ),
    }
    made = (_at(lib.NOW) - timedelta(days=2)).isoformat()
    # She has looked it over, so the check-in on a new portrait does not open by itself. The
    # weekly scan made it.
    conn.execute(
        "INSERT INTO taste_portraits (user_id, portrait, summary, made_at, fingerprint,"
        " with_history, note, note_at, seen_made_at, made_by)"
        " SELECT id, ?, ?, ?, 'e2e', 1, ?, ?, ?, 'scan'"
        " FROM admin_users WHERE username = 'amy'",
        (json.dumps(portrait), portrait["summary"], made, "Less horror, please.", made, made),
    )
    conn.executemany(
        "INSERT INTO played_titles (username, media_type, title, played_at) VALUES (?, ?, ?, ?)",
        [
            ("amy", "tv", "The Long Coast", made),
            ("amy", "movie", "Bramble & Finch", made),
            ("bob", "movie", "Brass Sparrow", made),
        ],
    )


def _amy_noted(conn: sqlite3.Connection, minutes_ago: int) -> str:
    """amy wrote a new note *minutes_ago*, which asked for an update then; when that was."""
    at = (_at(lib.NOW) - timedelta(minutes=minutes_ago)).isoformat()
    conn.execute(
        "UPDATE taste_portraits SET note = 'Less horror, and anything set at sea.', note_at = ?,"
        " asked_at = ?",
        (at, at),
    )
    return at


def _taste_updating(conn: sqlite3.Connection, world: World) -> None:
    """As taste, with amy's portrait being made again from the note she wrote a moment ago:
    the run is never finished, so it reads as being made for a quarter of an hour."""
    _taste(conn, world)
    at = _amy_noted(conn, 0)
    conn.execute(
        "INSERT INTO taste_portrait_runs (user_id, requested_by, started_at)"
        " SELECT id, 'person', ? FROM admin_users WHERE username = 'amy'",
        (at,),
    )


def _taste_held(conn: sqlite3.Connection, world: World) -> None:
    """As taste, with a note amy wrote twenty minutes ago whose update failed, so the next
    waits until the hour since she asked is up."""
    _taste(conn, world)
    at = _amy_noted(conn, 20)
    conn.execute(
        "INSERT INTO taste_portrait_runs (user_id, requested_by, status, started_at,"
        " finished_at) SELECT id, 'person', 'failed', ?, ? FROM admin_users"
        " WHERE username = 'amy'",
        (at, at),
    )


def _taste_moved(conn: sqlite3.Connection, world: World) -> None:
    """As taste, with amy's portrait made an hour ago by the weekly scan, over one she last
    looked over: coastal drama was 52% and gentle comedy 20%, heists are new, and quiet
    thrillers have gone. She has played enough since for picks of her own, so Watch tells her
    that her taste moved: the strip under Recommended and the dot on her profile button."""
    _taste(conn, world)
    played = (_at(lib.NOW) - timedelta(days=1)).isoformat()
    conn.executemany(
        "INSERT INTO played_titles (username, media_type, title, played_at) VALUES (?, ?, ?, ?)",
        [
            ("amy", "movie", "Fourteen Summers", played),
            ("amy", "movie", "Brass Sparrow", played),
            ("amy", "tv", "Echoes of Aldermoor", played),
        ],
    )
    conn.execute(
        "UPDATE taste_portraits SET made_by = 'scan', made_at = ?, seen_made_at = ?,"
        " prev_shares = ?",
        (
            (_at(lib.NOW) - timedelta(hours=1)).isoformat(),
            (_at(lib.NOW) - timedelta(days=9)).isoformat(),
            json.dumps(
                {"slow-burn-coastal-drama": 52, "gentle-period-comedy": 20, "quiet-thrillers": 28}
            ),
        ),
    )


def _taste_old(conn: sqlite3.Connection, world: World) -> None:
    """As taste, with amy's portrait as one kept before styles had keys, offers or their
    anchors found: each lane only a name, a share, its anchors' titles and what it loves."""
    _taste(conn, world)
    raw = json.loads(conn.execute("SELECT portrait FROM taste_portraits").fetchone()[0])
    raw["lanes"] = [
        {k: lane[k] for k in ("name", "share", "anchors", "loves")} for lane in raw["lanes"]
    ]
    del raw["offers"]
    conn.execute("UPDATE taste_portraits SET portrait = ?", (json.dumps(raw),))


_ADDS: dict[str, Callable[[sqlite3.Connection, World], None]] = {
    "usual": lambda conn, world: None,
    "making_room": _making_room,
    "stopped": _stopped,
    "waiting": _waiting,
    "searching": _searching,
    "limit": _limit,
    "limit_allowed": _limit_allowed,
    "untrusted": _untrusted,
    "trial": _trial,
    "off": _off,
    "no_arr": _no_arr,
    "upgrade": _upgrade,
    "fresh": lambda conn, world: None,
    "fresh_closed": lambda conn, world: None,
    "fresh_spent": lambda conn, world: None,
    "setup_partial": _setup_partial,
    "ai_anthropic": lambda conn, world: None,  # its keys need the secret key: see apply
    "mail": _mail,
    "no_mail": _no_mail,
    "ai_budget_near": _ai_budget_near,
    "picks": _picks,
    "picks_pool": _picks_pool,
    "home": _home,
    "taste": _taste,
    "taste_updating": _taste_updating,
    "taste_held": _taste_held,
    "taste_moved": _taste_moved,
    "taste_old": _taste_old,
}


def apply(conn: sqlite3.Connection, world: World, name: str, secret_key: str) -> None:
    """Put the app in state *name*, from nothing."""
    if name not in _ADDS:
        raise ValueError(f"no state {name!r}; there are {', '.join(STATES)}")
    world.start_clock(lib.NOW)
    world.state, world.steps, world.playing, world.returned = name, [], [], set()
    world.plex_tv, world.pin_polls = "approve", 0
    world.disks = {disk: (total * GB, free * GB) for disk, (total, free) in lib.DISKS.items()}
    world.arr = _arr_lists()
    conn.commit()
    # Rows the app made while the last state was looked at may point at the library's.
    conn.execute("PRAGMA foreign_keys=OFF")
    # The audit log refuses deletes; a state's History starts again, so the guard is lifted
    # for the wipe and put back as it was.
    guard = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'trigger' AND name = 'audit_log_no_delete'"
    ).fetchone()[0]
    try:
        conn.execute("BEGIN")
        conn.execute("DROP TRIGGER audit_log_no_delete")
        for table in _TABLES:
            conn.execute(f"DELETE FROM {table}")  # nosec B608 - names are this module's
        # What each person did with the invitation to get to know them is the last state's too.
        conn.execute(
            "UPDATE admin_users SET taste_invite_seen_at = NULL, taste_invite_later_until = NULL"
        )
        conn.execute(guard)
        conn.commit()
    finally:
        conn.rollback()
        conn.execute("PRAGMA foreign_keys=ON")
    if name in FRESH:
        conn.commit()
        return
    _settings(conn, secret_key, arr=name not in ("no_arr", "setup_partial"))
    _mail_setup(conn, secret_key, on=name in ("mail", "no_mail"))
    _seed_library(conn, world)
    _ADDS[name](conn, world)
    if name in ("ai_anthropic", *TASTE):
        _ai_anthropic(conn, secret_key)
    conn.commit()


def step(conn: sqlite3.Connection, world: World) -> str | None:
    """Take the state's next timed step; what it did, or None once none is left."""
    if not world.steps:
        return None
    return world.steps.pop(0)(conn)


def download(
    conn: sqlite3.Connection,
    world: World,
    title: str,
    stage: str,
    percent: int = 0,
    seasons: Sequence[int] | None = None,
) -> None:
    """Move a download of *title* (a film, or ``<show> · Season N``) to *stage*.

    A show named whole moves the evicted seasons in *seasons*, as the page's request names
    them in ``search_seasons``, or all of them when none are named.

    queued: Download again was pressed (its History line is written) and the service queued
    it. downloading: *percent* of it is fetched. ready: it is in the library again and the
    queue row is gone. An evicted title is matched to its eviction; any other is a new one.
    """
    from mediaman.web.repository.library_api import record_redownload

    if stage not in DOWNLOAD_STEPS:
        raise ValueError(f"no download step {stage!r}; there are {', '.join(DOWNLOAD_STEPS)}")
    evicted_seasons = [e.season for e in lib.EVICTIONS if e.show == title and e.season is not None]
    if evicted_seasons:
        # A show named whole: each season asked for goes the same way.
        for n in evicted_seasons:
            if seasons is not None and n not in seasons:
                continue
            download(conn, world, f"{title} · Season {n}", stage, percent)
        return
    evicted = next(
        (
            e
            for e in lib.EVICTIONS
            if (e.title if e.show is None else f"{e.show} · {e.title}") == title
        ),
        None,
    )
    size = evicted.gb if evicted else 20.0
    show, _, season = title.partition(" · Season ")
    tmdb, tvdb = title_ids(title)
    qid = 100 + zlib.crc32(title.encode()) % 900
    # The year Plex and the made-up TMDB give a returned title.
    first = next((x.year for x in lib.SHOWS if x.title == show), 2018)
    year = first + int(season) - 1 if season else 2019
    _wanted(world, title, on_disk=stage == "ready")
    key = str(90000 + qid)
    if stage != "ready":
        world.returned.discard(key)
    if stage == "queued":
        record_redownload(
            conn,
            audit_id=f"tvdb:{tvdb}:s{season}" if season else f"tmdb:{tmdb}",
            audit_detail=f"Re-downloaded '{title}' by amy",
            actor="amy",
            email=None,
            title=title,
            media_type="tv" if season else "movie",
            service=_service(title),
            tmdb_id=None if season else tmdb,
            tvdb_id=tvdb if season else None,
            season_number=int(season) if season else None,
        )
        _put_queue(world, title, _queue_row(title, size, 0, qid=qid))
        return
    if stage == "downloading":
        _put_queue(world, title, _queue_row(title, size, max(percent, 1) / 100, qid=qid))
        return
    _put_queue(world, title, None)
    # The number the Plex stub serves a returned title under.
    world.returned.add(key)
    with conn:
        conn.execute(
            "INSERT OR REPLACE INTO media_items (id, title, media_type, show_title, season_number,"
            " plex_library_id, plex_rating_key, show_rating_key, added_at, file_path,"
            " file_size_bytes, tmdb_id, tvdb_id, year) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                key,
                show if season else title,
                "tv_season" if season else "movie",
                show if season else None,
                int(season) if season else None,
                2 if season else 1,
                key,
                back_show_key(show) if season else None,
                world.now().isoformat(),
                f"{lib.TV_DISK}/{show}/Season {season}" if season else f"{lib.MOVIES_DISK}/{title}",
                int(size * GB),
                None if season else tmdb,
                tvdb if season else None,
                year,
            ),
        )


def _wanted(world: World, title: str, *, on_disk: bool) -> None:
    """Have Radarr or Sonarr monitor *title* again, as Download again asks, and with *on_disk*
    hold its files."""
    show, _, season = title.partition(" · Season ")
    arr = world.arr.get(_service(title))
    if arr is None:
        return
    if not season:
        movie = next((m for m in arr["movie"] if m["title"] == title), None)
        if movie is not None:
            movie["monitored"] = True
            movie["hasFile"] = movie["hasFile"] or on_disk
        return
    row = next((r for r in arr["series"] if r["title"] == show), None)
    held = next(
        (x for x in (row or {}).get("seasons", []) if x["seasonNumber"] == int(season)), None
    )
    if held is not None:
        held["monitored"] = True
        held["statistics"]["episodeCount"] = EPISODES
        if on_disk:
            held["statistics"]["episodeFileCount"] = EPISODES


def play(world: World, title: str, person: str) -> None:
    """Have Plex report *person* playing *title* (a film, or ``<show> · Season N``); an empty
    *title* stops everything playing."""
    if not title:
        world.playing = []
        return
    if title not in keys():
        raise ValueError(f"the library has no {title!r}")
    world.playing.append((title, person))
