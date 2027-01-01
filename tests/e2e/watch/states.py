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
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any

from tests.e2e.watch import library as lib
from tests.e2e.watch import (
    states_admin,
    states_disks,
    states_household,
    states_setup,
    states_sign_in,
    states_viewer_screens,
)
from tests.e2e.watch.library import GB

if TYPE_CHECKING:
    from mediaman.domain.engine.api import TitleKey
    from tests.helpers.fake_engine import FakeEngine

PLEX = "http://plex.test:32400"
NZBGET = "http://nzbget.test:6789"

STATES = (
    "usual",
    "making_room",
    "stopped",
    "waiting",
    "searching",  # a film bob asked for, looked for 20 times, and two films on the calendar
    "limit",
    "limit_allowed",
    "untrusted",
    "trial",  # an old value, saved by an earlier version: reads as off
    "off",
    "fresh",  # no account yet: the first-visit setup, its code printed in the log
    "fresh_closed",  # ... after its 30 minutes have run out
    "fresh_spent",  # ... after 1000 wrong tries, spread over addresses
    "setup_partial",  # amy has Plex and libraries, and no download client or email
    "ai_anthropic",  # keys for OpenAI and Claude, Claude in use, and this month's calls of both
    "mail",
    "no_mail",
    "ai_budget_near",  # this month's AI spending at 85% of its cap: admins are warned
    "picks",  # amy's own picks, some made since her last visit, and an older shared batch
    "picks_pool",  # ... and older ones, 44 in all over four batches, past the pool of 40
    "home",  # as picks, amy part way through films, some left long ago, an ask come in, two on their way
    "home_next",  # as home, amy having watched a show's first episode, so its second is up next
    "home_new",  # as home, with two pages and more of new films, and two in Up next asked for
    "taste",  # Claude keyed as in ai_anthropic; amy has a taste portrait and a note, bob none
    "taste_updating",  # ... and a new one of amy's being made from a note she just wrote
    "taste_held",  # ... and a note of amy's that waits for its update until the hour is up
    "taste_moved",  # ... a scan's, an hour ago, over one with other shares she last looked over
    "taste_old",  # ... kept before styles had their anchors found, so it has no posters yet
    # Quality & Files, in Settings:
    "files",  # three libraries set up, rules of their own and a download folder
    "files_first",  # nothing set up yet: what Plex lists, and the folders guessed for it
    "files_wrong",  # a full folder that may not be deleted from, two missing, a library not set up
    "files_many",  # seven named rules and 34 refused words
    "files_long",  # long folders, rules and words
    "files_titles",  # as files, with four of the library's titles in the engine's own tables too
    *states_viewer_screens.STATES,
    *states_setup.STATES,
    *states_sign_in.STATES,
    *states_admin.STATES,
    *states_household.STATES,
    *states_disks.STATES,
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
EPISODES = lib.EPISODES
# How long before the state's time the library came in: its imports are then no longer listed as
# recent, and every episode it holds has aired.
_SEEDED = timedelta(days=100)

# The rows a state owns; wiped before each state. Children before the rows they point at.
_TABLES = (
    "scheduled_actions",
    "kept_shows",
    "copy_checks",
    "watch_progress",
    "watch_dismissed",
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
    # What Quality & Files shows of the engine's own tables.
    "turned_down",
    "engine_episodes",
    "engine_episode_files",
    "engine_seasons",
    "engine_series",
    "engine_movie_files",
    "engine_movies",
    "engine_library_settings",
    "engine_parted_files",
    "engine_moves",
    "engine_root_folders",
    "engine_disks",
    "engine_remote_path_mappings",
    # What signing in and connecting a Claude leave behind.
    "mcp_confirmations",
    "mcp_spent_refresh",
    "oauth_access_tokens",
    "oauth_codes",
    "mcp_connections",
    "oauth_clients",
    "claude_windows",
    "passkeys",
    "sign_in_security",
    "recovery_codes",
    "auth_challenges",
    "sign_in_steps",
    "reauth_tickets",
    "login_failures",
    # What a state may have read of TMDB for the library, and its scores.
    "title_meta",
    "ratings_cache",
)


def _at(text: str) -> datetime:
    at = datetime.fromisoformat(text if "T" in text else f"{text}T12:00:00")
    return at.replace(tzinfo=UTC) if at.tzinfo is None else at


@dataclass
class World:
    """What the stand-in's fakes answer and its clock reads; the server keeps one.

    ``disks`` is each library folder's ``(total, free)`` in bytes, or why it cannot be
    trusted. ``engine`` is the download engine the app runs on, made anew for each state.
    """

    disks: dict[str, tuple[int, int] | str] = field(default_factory=dict)
    # Quality & Files' made-up folders: (total GB, free GB, may mediaman delete there).
    folders: dict[str, tuple[int, int, str]] = field(default_factory=dict)
    engine: FakeEngine = field(init=False)
    steps: list[Callable[[sqlite3.Connection], str]] = field(default_factory=list)
    #: (title, person) of each Plex session playing now
    playing: list[tuple[str, str]] = field(default_factory=list)
    #: the drawn poster of a title, by its Plex key, where the usual gradient will not do
    posters: dict[str, str] = field(default_factory=dict)
    #: the Plex key of each evicted title that has come back since the state began
    returned: set[str] = field(default_factory=set)
    #: how plex.tv answers a sign-in: "approve", or "no_server" for an account that owns none
    plex_tv: str = "approve"
    #: how many times the PIN has been asked about since it was made
    pin_polls: int = 0
    state: str = ""
    #: the services that do not answer: "plex", "nzbget"
    down: set[str] = field(default_factory=set)
    #: whether Plex's libraries hold nothing
    bare: bool = False
    #: the token hash of each TV that answers
    tvs_on: set[str] = field(default_factory=set)
    #: the rows of somebody a state took out, by table, for the next one to put back
    removed: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    #: where the server keeps the folders that stand for disks, in the states with several
    disk_base: str | None = None
    #: MEDIAMAN_DELETE_ROOTS as the server started with it
    delete_roots: str = ""
    #: the mount table the app reads in every other state
    mountinfo: str = ""
    #: folder -> the disk it is on, where two folders are one disk
    devices: dict[str, str] = field(default_factory=dict)
    #: the ``(total, free)`` bytes of each disk's folder, and of all that is in it
    disk_sizes: dict[str, tuple[int, int]] = field(default_factory=dict)
    #: the Plex that has its libraries in those folders, and the NZBGet beside it
    plex_disks: Any = None
    nzbget_disks: Any = None
    #: whether the disks' setup is run, as the app's own tick would; and what Plex waits on
    ticking: bool = False
    release: threading.Event = field(default_factory=threading.Event)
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

    def later(self, minutes: int) -> None:
        self._base += timedelta(minutes=minutes)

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
    # A state's own shows run past nine seasons, which would reach into the next show's keys.
    if j < lib.DEFAULT_SHOWS:
        return str(4000 + j * 10 + n)
    return str(7_000_000 + j * 100 + n)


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
        " added_at, file_path, file_size_bytes, last_watched_at, tmdb_id, year,"
        " first_listed_at) VALUES (?, ?, 'movie', 1, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            key,
            m.title,
            key,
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
        " plex_library_id, plex_rating_key, show_rating_key, added_at, file_path,"
        " file_size_bytes, last_watched_at, tvdb_id, year, episode_count, first_listed_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            key,
            s.title,
            "anime_season" if s.anime else "tv_season",
            s.title,
            n,
            lib_id,
            key,
            show_key(j),
            _at(added or s.added).isoformat(),
            f"{lib.TV_DISK}/{s.title}/Season {n:02d}",
            int((gb or s.seasons[n]) * GB),
            _at(s.watched).isoformat() if s.watched else None,
            7000 + j,
            s.year,
            s.episodes_here(n),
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
        if j is not None:
            return None, 7000 + j
        k = next((k for k, s in enumerate(lib.OUTSIDE_SHOWS) if s.title == show), None)
        return None, 7800 + k if k is not None else 8000 + made_up
    i = next((i for i, m in enumerate(lib.MOVIES) if m.title == title), None)
    if i is not None:
        return 5000 + i, None
    k = next((k for k, m in enumerate(lib.OUTSIDE_MOVIES) if m.title == title), None)
    return (5500 + k if k is not None else 9000 + made_up), None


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
        elif m.status in ("none_found", "hand_picked", "not_tracked"):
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


def _settings(conn: sqlite3.Connection, secret_key: str) -> None:
    _set(conn, "setup_finished", "true")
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
    # What only some states save: left, it would be the next one's too.
    conn.execute(
        "DELETE FROM settings WHERE key LIKE 'openai%' OR key LIKE 'anthropic%'"
        " OR key LIKE 'sonarr%' OR key LIKE 'radarr%' OR key LIKE 'ai\\_%' ESCAPE '\\'"
    )


def _download_client(conn: sqlite3.Connection, secret_key: str, *, on: bool) -> None:
    """The engine set up as an install that downloads has it, with an indexer and its NZBGet
    the stand-in's, or with *on* False neither."""
    from mediaman.domain.engine import config_store

    conn.execute("DELETE FROM engine_download_clients")
    conn.execute("DELETE FROM engine_indexers")
    conn.commit()
    if on:
        config_store.add_client(
            conn, secret_key, kind="nzbget", name="NZBGet", url=NZBGET, password="nzbget-e2e"
        )
        config_store.add_indexer(
            conn, secret_key, name="Indexer", base_url="http://indexer.test", api_key="k",
            now=lib.NOW,
        )  # fmt: skip


# --- the library a person brings in at setup -------------------------------------------------

#: Where Plex says the Films library's files are, under the app's data folder.
PLEX_FILMS = "e2e-roots/plex-films"
#: Where Sonarr and Radarr each keep their titles, under the app's data folder; a test makes the
#: folders or not.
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
    if path == "system/status":
        return {"appName": app.capitalize()}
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


# --- the download engine ----------------------------------------------------------------------


def _engine_key(title: str) -> tuple[TitleKey, int | None]:
    """The engine's key of the film *title*, or of the show of ``<show> · Season N``, and the
    season."""
    from mediaman.domain.engine.api import TitleKey

    season = title.partition(" · Season ")[2]
    tmdb, tvdb = title_ids(title)
    if season:
        assert tvdb is not None
        return TitleKey("tv", show_tmdb(tvdb)), int(season)
    assert tmdb is not None
    return TitleKey("movie", tmdb), None


def _air_dates(year: int) -> list[date]:
    """The day each episode of a season of *year* aired, as the fake Plex says."""
    return [date(year, 3, e * 3) for e in range(1, EPISODES + 1)]


def _know_show(
    engine: FakeEngine,
    key: TitleKey,
    show: str,
    tvdb: int,
    year: int,
    seasons: dict[int, list[date]],
    *,
    anime: bool = False,
) -> None:
    """Have the metadata source know *show*, begun in *year*, each season of *seasons* with its
    episodes' air dates."""
    from mediaman.domain.engine.api import EpisodeRef

    engine.know_show(
        key.tmdb_id,
        show,
        tvdb_id=tvdb,
        year=year,
        anime=anime,
        seasons=seasons,
        titles={
            EpisodeRef(n, e): f"Episode {e}"
            for n, dates in seasons.items()
            for e in range(1, len(dates) + 1)
        },
    )


def _track(engine: FakeEngine, title: str) -> tuple[TitleKey, frozenset[int] | None]:
    """Have the engine know and track *title*, one it may never have had; its key, and the
    season it is of."""
    key, season = _engine_key(title)
    tracked = engine.title_for(key.kind, tmdb_id=key.tmdb_id)
    if season is None:
        if tracked is None:
            engine.know_movie(key.tmdb_id, title, year=2019)
            engine.add_title(key)
        return key, None
    seasons = frozenset({season})
    if tracked is None:
        tvdb = title_ids(title)[1]
        assert tvdb is not None
        _know_show(
            engine, key, title.partition(" · Season ")[0], tvdb, 2018, {season: _air_dates(2026)}
        )
        engine.add_title(key, seasons)
    elif season not in {s.number for s in engine.states([key])[key].seasons}:
        engine.add_episodes(key.tmdb_id, season, _air_dates(2026))
    return key, seasons


def _download(
    engine: FakeEngine, title: str, size_gb: float, done: float, indexer: str = "Stand-in"
) -> str:
    """Have the engine download *title* (a film, or ``<show> · Season N`` as one pack), *done*
    of it fetched: waiting its turn at 0, being moved into the library at 1. Its ref."""
    from mediaman.domain.engine.api import EpisodeRef, QueueStatus, Release

    key, seasons = _track(engine, title)
    size = int(size_gb * GB)
    ref = next(
        (
            q.ref
            for q in engine.queue()
            if q.key == key
            and q.status is not QueueStatus.SEARCHING
            and (seasons is None or any(e.season in seasons for e in q.episodes))
        ),
        None,
    )
    if ref is None:
        # Wanted again, as Download again asks; an evicted title or season is no longer.
        engine.set_wanted(key, True, seasons)
        season = None if seasons is None else min(seasons)
        show = title.partition(" · Season ")[0]
        spec = next((s for s in lib.SHOWS if s.title == show), None)
        count = EPISODES if spec is None or season is None else spec.episodes_here(season)
        release = Release(
            key,
            guid=title,
            indexer_id=1,
            indexer=indexer,
            name=f"{title}.2160p.WEB-DL",
            quality="WEBDL-2160p",
            size_bytes=size,
            age_days=1,
            episodes=()
            if season is None
            else tuple(EpisodeRef(season, e) for e in range(1, count + 1)),
            season_pack=season is not None,
        )
        engine.offer(release)
        ref = engine.grab(release, replace_existing=bool(engine.files_of(key, season)))
    if done > 0:
        left = int(size * (1 - done))
        # Twelve minutes to go.
        engine.progress(ref, left, bytes_per_second=left // 720)
    if done >= 1:
        engine.downloaded(ref)
    return ref


def _land(engine: FakeEngine, title: str, size_gb: float) -> None:
    """The download of *title* is imported: it is in the library, and no longer in the queue."""
    engine.finish(_download(engine, title, size_gb, 1.0))


def _library_engine(world: World) -> FakeEngine:
    """The engine as the deletion pass leaves it: the library with its files, and each evicted
    film and season tracked, evicted and not wanted."""
    from mediaman.domain.engine.api import TitleKey
    from tests.helpers.fake_engine import FakeEngine

    engine = FakeEngine(
        now=world.now() - _SEEDED,
        roots={"movie": lib.MOVIES_DISK, "tv": lib.TV_DISK, "anime": lib.TV_DISK},
    )
    for i, m in enumerate(lib.MOVIES):
        if m.status != "not_tracked":
            engine.know_movie(5000 + i, m.title, year=m.year)
            engine.add_title(TitleKey("movie", 5000 + i))
            _land(engine, m.title, m.gb)
    held = {s.title: s for s in lib.SHOWS}
    evicted: dict[str, list[int]] = {}
    for e in lib.EVICTIONS:
        if e.show is not None:
            assert e.season is not None
            evicted.setdefault(e.show, []).append(e.season)
        elif not any(m.title == e.title for m in lib.MOVIES):
            key, _ = _track(engine, e.title)
            engine.forget_files(key)
    for show in {**held, **evicted}:
        s = held.get(show)
        sizes = s.seasons if s else {}
        gone = evicted.get(show, [])
        numbers = sorted({*sizes, *gone})
        tvdb = title_ids(f"{show} · Season {numbers[0]}")[1]
        assert tvdb is not None
        key = TitleKey("tv", show_tmdb(tvdb))
        year = s.year if s else 2018
        unheld = s.unheld if s else {}
        aired = {
            n: s.air_dates(n) if s else _air_dates(year + n - 1)
            for n in sorted({*numbers, *unheld})
        }
        _know_show(engine, key, show, tvdb, year, aired, anime=s is not None and s.anime)
        engine.add_title(key, frozenset(aired) if 0 in aired else None)
        for n, gb in sizes.items():
            _land(engine, f"{show} · Season {n}", gb)
        # Not wanted, so the page offers them.
        if s and (lacking := frozenset({*unheld, *s.here})):
            engine.set_wanted(key, False, lacking)
        for n in gone:
            engine.forget_files(key, n)
    engine.advance(_SEEDED)
    return engine


def show_tmdb(tvdb_id: int) -> int:
    """The TMDB id of the show whose TVDB id is *tvdb_id*."""
    return 10000 + tvdb_id


def _asked_by_viewer(conn: sqlite3.Connection, world: World, title: str) -> None:
    """Note bob, the viewer, as having asked for the download of *title*."""
    from mediaman.domain.downloads import requested

    key, _ = _engine_key(title)
    requested.record(conn, "bob", key.kind, key.tmdb_id, world.now())


def _notice_key(title: str) -> str:
    """The title of a download as an eviction notice stores it."""
    from mediaman.domain.eviction.incoming import notice_key

    return notice_key(_engine_key(title)[0])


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
            for_key=None if for_title is None else _notice_key(for_title),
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
                    for_key=_notice_key(landing),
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
        _land(world.engine, landing, gb)
        world.free_more(lib.TV_DISK, -int(gb * GB))
        return f"{landing} landed"

    return [evict(k) for k in range(first, len(lib.MAKING_ROOM))] + [landed]


def _making_room(conn: sqlite3.Connection, world: World) -> None:
    _, _, gb, landing = _room_for()
    world.start_clock(lib.MAKING_ROOM_AT)
    _download(world.engine, landing, gb, 0.6)
    _asked_by_viewer(conn, world, landing)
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
    _download(world.engine, landing, gb, 0.6)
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
        held=json.dumps(
            [
                {
                    "title": landing,
                    "key": _notice_key(landing),
                    "kind": "waiting",
                    "need": int(gb * GB),
                }
            ]
        ),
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
                for_key=_notice_key(landing),
            )
        return f"{title} · Season {n} freed its space; making room again"

    world.steps = [checked, *rest]


def _waiting(conn: sqlite3.Connection, world: World) -> None:
    title, gb = lib.WAITING
    # Every film on the disk is kept but the one that arrived today, so nothing there can go.
    for i, m in enumerate(lib.MOVIES):
        if m.status not in ("kept", "arrived_today"):
            _keep(conn, world, movie_key(i))
    _download(world.engine, title, gb, 1.0)
    _asked_by_viewer(conn, world, title)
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


#: The film the ``searching`` state has the engine look for, its TMDB id, and the two its
#: calendar has coming: (title, TMDB id, the day it can be had at home).
SEARCHED = ("Northern Reach", 5901)
CALENDAR = (("Copper Kettle", 5902, "2026-12-15"), ("Winter Orchard", 5903, "2027-01-08"))


def _searching(conn: sqlite3.Connection, world: World) -> None:
    from mediaman.domain.downloads import requested
    from mediaman.domain.engine.api import TitleKey

    engine = world.engine
    for name, tmdb_id, day in CALENDAR:
        out = date.fromisoformat(day)
        engine.know_movie(tmdb_id, name, year=out.year, release_date=out)
        engine.add_title(TitleKey("movie", tmdb_id))
    title, tmdb = SEARCHED
    key = TitleKey("movie", tmdb)
    released = world.now().date() - timedelta(days=30)
    engine.know_movie(tmdb, title, year=2026, release_date=released)
    # Looked for two days, long enough for Abandon: 20 searches, the last an hour ago.
    engine.advance(-timedelta(days=2))
    engine.add_title(key)
    for _ in range(19):
        engine.run_searches()
        engine.search_now(key)
    engine.advance(timedelta(days=2, hours=-1))
    engine.run_searches()
    engine.advance(timedelta(hours=1))
    requested.record(conn, "bob", "movie", tmdb, world.now())


def _limit(conn: sqlite3.Connection, world: World) -> None:
    title, gb = lib.LIMIT
    landing = f"{title} · Season 1"
    _download(world.engine, landing, gb, 0.3)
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


def _setup_partial(conn: sqlite3.Connection, world: World) -> None:
    """Plex and the libraries are saved; no download client, email or address is."""
    conn.execute("DELETE FROM settings WHERE key = 'setup_finished'")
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
    who: str = "amy",
) -> None:
    """*who* has played *done* of the episode or film *key* (of the show *show*) by *played*."""
    conn.execute(
        "INSERT INTO watch_progress (username, rating_key, show_rating_key, position_s,"
        " duration_s, watched, updated_at, seen_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            who,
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
    44 in all, more than the pool of 40 holds."""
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


def _home_next(conn: sqlite3.Connection, world: World) -> None:
    """amy's home, and she watched Signal Fires' first episode yesterday, so its second, not
    started, is up next."""
    _home(conn, world)
    titles = keys()
    _progress(
        conn,
        titles["Signal Fires · Season 1"] + "01",
        titles["Signal Fires"],
        "2026-12-11T22:00:00",
        done=1,
        watched=True,
    )


def _home_new(conn: sqlite3.Connection, world: World) -> None:
    """amy's home, seventy films more, new this week, and requests of hers for the film she
    played this morning and for one she is part way through besides."""
    _home(conn, world)
    for title in ("Midnight at the Orchard", "The Blue Hour"):
        playing = next(i for i, m in enumerate(lib.MOVIES) if m.title == title)
        conn.execute(
            "INSERT INTO download_notifications (email, title, media_type, tmdb_id, service,"
            " notified, created_at, username) VALUES ('', ?, 'movie', ?, 'radarr', 1, ?, 'amy')",
            (title, 5000 + playing, _at("2026-12-01T18:00:00").isoformat()),
        )
    for n in range(70):
        film = lib.Movie(f"Newcomer {n:02}", 4.0, "2026-12-05T12:00:00")
        _insert_movie(conn, 900 + n, film)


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


# --- Quality & Files -------------------------------------------------------------------------

_ANIME_DISK = "/media/anime"
_DOWNLOADS = "/data/downloads/done"
_FOLDERS = {
    lib.MOVIES_DISK: (8000, 2100, "yes"),
    lib.TV_DISK: (4000, 640, "yes"),
    _ANIME_DISK: (4000, 640, "yes"),
    _DOWNLOADS: (500, 200, "yes"),
}
_WORDS = (  # noqa: SIM905 - a list of thirty words reads better as text
    "HDCAM hardsub CAMRip TELESYNC workprint screener korsub dubbed upscaled colourised 3D"
    " half-sbs cropped watermarked sample recut subbed dual lossy vhs betamax laserdisc preair"
    " internal readnfo nuked retail bootleg fanedit openmatte micdubbed lineaudio hc aiupscale"
).split()


def _stand_in_folders(world: World) -> None:
    """Have Quality & Files find *world*'s made-up folders: real ones would show the
    stand-in's own temporary paths."""
    from mediaman.domain.engine import quality_files

    real = quality_files._read_folder
    if getattr(real, "stands_in", False):
        return

    def read(key: str, delete_roots: list[str]) -> Any:
        if not world.folders:
            return real(key, delete_roots)
        if key.startswith("\0"):
            return [p for p in world.folders if os.path.dirname(p) == key[1:]]
        if key not in world.folders:
            return {"exists": False, "total_bytes": None, "free_bytes": None, "deletable": None}
        total, free, deletable = world.folders[key]
        return {
            "exists": True,
            "total_bytes": total * GB,
            "free_bytes": free * GB,
            "deletable": deletable,
        }

    read.stands_in = True  # type: ignore[attr-defined]
    quality_files._read_folder = read


def _default_profiles(conn: sqlite3.Connection) -> None:
    """The two rules an install starts with, and no others."""
    from mediaman.platform.db.engine_schema import DEFAULT_PROFILE_NAMES

    conn.execute("DELETE FROM engine_quality_profiles")
    conn.executemany(
        "INSERT INTO engine_quality_profiles (name, kind, min_quality, cutoff_quality,"
        " max_quality) VALUES (?, ?, 'HDTV-720p', 'Bluray-1080p', 'Bluray-1080p')",
        [(name, kind) for kind, name in DEFAULT_PROFILE_NAMES.items()],
    )


def _rules(conn: sqlite3.Connection, name: str, kind: str, **fields: Any) -> int:
    """Rules of their own, taking 720p to 1080p unless *fields* say otherwise."""
    from mediaman.domain.engine import config_store
    from mediaman.domain.engine.release import quality

    ladder = quality.ladder("movie" if kind == "movie" else "tv")
    ranks = {q.name: tier for tier, held in enumerate(ladder) for q in held}
    bounds = {
        "min_quality": "HDTV-720p",
        "cutoff_quality": "Bluray-1080p",
        "max_quality": "Bluray-1080p",
        **fields,
    }
    return config_store.add_profile(conn, name=name, kind=kind, rank=ranks.get, **bounds)


def _profile_id(conn: sqlite3.Connection, name: str) -> int:
    found = conn.execute(
        "SELECT id FROM engine_quality_profiles WHERE name = ?", (name,)
    ).fetchone()
    return int(found[0])


def _title(conn: sqlite3.Connection, kind: str, title: str, tmdb_id: int, **fields: Any) -> int:
    """A film or show of the engine's own tables, in its kind's library."""
    from mediaman.domain.engine.library import store

    library, folder = ("1", lib.MOVIES_DISK) if kind == "movie" else ("2", lib.TV_DISK)
    root = conn.execute("SELECT id FROM engine_root_folders WHERE path = ?", (folder,)).fetchone()
    add = store.add_movie if kind == "movie" else store.add_series
    return add(
        conn,
        tmdb_id=tmdb_id,
        title=title,
        now=lib.NOW,
        plex_library_id=library,
        root_folder_id=root[0] if root else None,
        **fields,
    )


def _set_up(conn: sqlite3.Connection, world: World) -> None:
    """The three libraries with their rules and folders."""
    from mediaman.domain.engine import config_store
    from mediaman.domain.engine.library import store

    world.folders = dict(_FOLDERS)
    anime = _rules(conn, "Anime", "tv", preferred_language="ja")
    for library, kind, profile, folder in (
        ("1", "movie", _profile_id(conn, "1080p films"), lib.MOVIES_DISK),
        ("2", "tv", _profile_id(conn, "1080p TV"), lib.TV_DISK),
        ("3", "anime", anime, _ANIME_DISK),
    ):
        root = store.add_root_folder(conn, kind, folder, lib.NOW)
        config_store.set_library_settings(
            conn, library, kind=kind, profile_id=profile, root_folder_id=root
        )


def _download_folder(conn: sqlite3.Connection, there: str, here: str) -> None:
    """Where the client's finished downloads are found. The client itself is made before the
    state is added."""
    from mediaman.domain.engine import config_store

    client = conn.execute("SELECT id FROM engine_download_clients").fetchone()
    config_store.add_path_mapping(conn, client[0], there, here)


def _on_disk(conn: sqlite3.Connection) -> None:
    """Films and episodes with files of several qualities, so that the pages can say how many
    are good enough and what a change of rules takes."""
    from mediaman.domain.engine.library import store

    films = (
        ("SDTV", 1.4, 3),
        ("WEBDL-720p", 3.5, 6),
        ("Bluray-720p", 6.0, 9),
        ("WEBDL-1080p", 7.5, 14),
        ("Bluray-1080p", 12.0, 21),
    )
    n = 0
    for quality, gb, count in films:
        for _ in range(count):
            n += 1
            film = _title(conn, "movie", f"Archive Film {n}", 6200 + n)
            store.add_movie_file(
                conn, film, f"{n}.mkv", lib.NOW,
                size_bytes=int(gb * GB), quality_name=quality, quality_known=1,
            )  # fmt: skip
    shows = (
        ("Saltmarsh", "2", (("SDTV", 0.4, 24), ("WEBDL-720p", 1.1, 60), ("WEBDL-1080p", 2.2, 90))),
        ("Cinder Vale", "3", (("WEBDL-720p", 0.9, 12), ("Bluray-1080p", 3.0, 36))),
    )
    for i, (name, library, held) in enumerate(shows):
        root = conn.execute(
            "SELECT id FROM engine_root_folders WHERE path = ?",
            (lib.TV_DISK if library == "2" else _ANIME_DISK,),
        ).fetchone()
        series = store.add_series(
            conn, tmdb_id=7300 + i, title=name, now=lib.NOW, plex_library_id=library,
            root_folder_id=root[0],
        )  # fmt: skip
        number = 0
        for quality, gb, count in held:
            for _ in range(count):
                number += 1
                season, episode = 1 + (number - 1) // 24, 1 + (number - 1) % 24
                store.add_season(conn, series, season)
                added = store.add_episode(conn, series, season, episode, monitored=1)
                store.add_episode_file(
                    conn, added, f"{season}/{episode}.mkv", lib.NOW,
                    size_bytes=int(gb * GB), quality_name=quality, quality_known=1,
                )  # fmt: skip


def _files(conn: sqlite3.Connection, world: World) -> None:
    _set_up(conn, world)
    conn.execute(
        "UPDATE engine_quality_profiles SET dolby_vision_allowed = 0, refused_terms = ?,"
        " max_mb_per_min = ? WHERE name = '1080p films'",
        (json.dumps(["HDCAM", "hardsub"]), 40 * 1024 / 120),
    )
    conn.execute(
        "UPDATE engine_quality_profiles SET refused_terms = ? WHERE name = '1080p TV'",
        (json.dumps(["hardsub"]),),
    )
    small = _rules(
        conn,
        "Small files for kids’ shows",
        "tv",
        min_quality="DVD",
        cutoff_quality="WEBDL-720p",
        max_quality="Bluray-720p",
        upgrades_allowed=False,
    )
    best = _rules(
        conn,
        "Best picture",
        "movie",
        min_quality="Bluray-1080p",
        cutoff_quality="Remux-2160p",
        max_quality="Remux-2160p",
    )
    conn.execute(
        "UPDATE engine_quality_profiles SET for_titles = 1 WHERE id IN (?, ?)", (small, best)
    )
    for i, name in enumerate(("Little Comet", "Moonfall Academy")):
        _title(conn, "tv", name, 7100 + i, profile_id=small)
    _title(conn, "movie", "Blue Meridian", 6100, profile_id=best)
    _download_folder(conn, "/downloads/done", _DOWNLOADS)

    _on_disk(conn)


def _files_first(conn: sqlite3.Connection, world: World) -> None:
    """Nothing set up: Plex lists the libraries, and their folders are found under Libraries
    & Paths."""
    world.folders = {p: _FOLDERS[p] for p in (lib.MOVIES_DISK, lib.TV_DISK)}


def _files_wrong(conn: sqlite3.Connection, world: World) -> None:
    _files(conn, world)
    world.folders[lib.MOVIES_DISK] = (8000, 0, "no")
    del world.folders[lib.TV_DISK], world.folders[_DOWNLOADS]
    conn.execute("DELETE FROM engine_library_settings WHERE plex_library_id = '3'")


def _files_many(conn: sqlite3.Connection, world: World) -> None:
    _files(conn, world)
    conn.execute(
        "UPDATE engine_quality_profiles SET refused_terms = ? WHERE name = '1080p films'",
        (json.dumps(_WORDS),),
    )
    for name in ("Subtitled films", "Old television", "Concerts", "Documentaries", "Sport"):
        named = _rules(conn, name, "tv" if "television" in name or name == "Sport" else "movie")
        conn.execute("UPDATE engine_quality_profiles SET for_titles = 1 WHERE id = ?", (named,))


def _files_long(conn: sqlite3.Connection, world: World) -> None:
    _files(conn, world)
    long = "/media/family-storage-array/shared/library/films-and-documentaries/over-the-years"
    conn.execute("UPDATE engine_root_folders SET path = ? WHERE path = ?", (long, lib.MOVIES_DISK))
    world.folders[long] = world.folders.pop(lib.MOVIES_DISK)
    conn.execute(
        "UPDATE engine_quality_profiles SET name = ? WHERE name LIKE 'Small files%'",
        (
            "Small files for the children’s shows we only keep until everyone has grown tired"
            " of them",
        ),
    )
    conn.execute(
        "UPDATE engine_quality_profiles SET refused_terms = ? WHERE name = '1080p films'",
        (
            json.dumps(
                ["HDCAM", "a very long refused phrase carried over from an older program years ago"]
            ),
        ),
    )
    conn.execute("DELETE FROM engine_remote_path_mappings")
    here = "/data/downloads/household/finished-and-unpacked/films-and-television"
    there = "D:\\Household Downloads\\Finished and unpacked\\Films and television"
    _download_folder(conn, there, here)
    world.folders[here] = (500, 200, "yes")


def _files_titles(conn: sqlite3.Connection, world: World) -> None:
    """Titles in the engine's own tables, which Settings reads, and an engine that keeps what is
    laid over them there, by the app's own code, so that their pages show it."""
    from dataclasses import replace

    from mediaman.domain.engine.api import Overrides, Title
    from mediaman.domain.engine.live import actions, reads
    from mediaman.platform.db import get_db

    _files(conn, world)
    shows = {s.title for s in lib.SHOWS}
    for name in ("Copper Lane", "The Weight of Rain", "Brightwater", "Parish Council"):
        key, _ = _engine_key(f"{name} · Season 1" if name in shows else name)
        _title(conn, key.kind, name, key.tmdb_id)
    engine = world.engine
    known = engine.title_for

    def title_for(kind: Any, **asked: Any) -> Title | None:
        title = known(kind, **asked)
        kept = title and reads.title_for(get_db(), kind, tmdb_id=title.key.tmdb_id)
        return replace(title, overrides=kept.overrides) if title and kept else title

    def set_overrides(key: TitleKey, overrides: Overrides) -> None:
        actions.set_overrides(get_db(), key, overrides)

    engine.title_for = title_for  # type: ignore[method-assign]
    engine.set_overrides = set_overrides  # type: ignore[method-assign]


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
    "home_next": _home_next,
    "home_new": _home_new,
    "taste": _taste,
    "taste_updating": _taste_updating,
    "taste_held": _taste_held,
    "taste_moved": _taste_moved,
    "taste_old": _taste_old,
    "files": _files,
    "files_first": _files_first,
    "files_wrong": _files_wrong,
    "files_many": _files_many,
    "files_long": _files_long,
    "files_titles": _files_titles,
    **states_viewer_screens.STATES,
}
# Theirs take nothing from the world, and want the secret key: see apply.
_ADDS.update(
    {
        n: (lambda c, w: None)
        for n in (
            *states_setup.STATES,
            *states_sign_in.STATES,
            *states_admin.STATES,
            *states_household.STATES,
            *states_disks.STATES,
        )
    }
)


def apply(conn: sqlite3.Connection, world: World, name: str, secret_key: str) -> None:
    """Put the app in state *name*, from nothing."""
    from mediaman.domain.engine import current
    from mediaman.domain.eviction.disks import library_disks, remember_disks
    from tests.helpers.fake_engine import FakeEngine

    if name not in _ADDS:
        raise ValueError(f"no state {name!r}; there are {', '.join(STATES)}")
    world.start_clock(lib.NOW)
    world.state, world.steps, world.playing, world.returned = name, [], [], set()
    world.plex_tv, world.pin_polls = "approve", 0
    world.down, world.bare = set(), False
    world.disks = {disk: (total * GB, free * GB) for disk, (total, free) in lib.DISKS.items()}
    world.folders = {}
    _stand_in_folders(world)
    states_viewer_screens.prepare(world, name)
    os.environ["MEDIAMAN_ENGINE"] = "on"
    # What a state with several disks allowed is not the next one's.
    if world.disk_base is not None:
        os.environ["MEDIAMAN_DELETE_ROOTS"] = world.delete_roots
    # An install with no account has no library yet.
    world.engine = FakeEngine(now=world.now()) if name in FRESH else _library_engine(world)
    current.publish(world.engine)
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
        _default_profiles(conn)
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
    states_admin.restore(conn)
    states_disks.restore(conn, world)
    # Before the sign-in states', which would make bob anew with another id.
    states_household.restore(conn, world)
    states_sign_in.restore(conn)
    _settings(conn, secret_key)
    _download_client(conn, secret_key, on=name != "setup_partial")
    _mail_setup(conn, secret_key, on=name in ("mail", "no_mail"))
    _seed_library(conn, world)
    _ADDS[name](conn, world)
    if name in states_setup.STATES:
        states_setup.STATES[name](conn, secret_key)
    if name in states_sign_in.STATES:
        states_sign_in.STATES[name](conn, secret_key)
    if name in states_admin.STATES:
        states_admin.STATES[name](conn, world, secret_key)
    if name in states_household.STATES:
        states_household.STATES[name](conn, world, secret_key)
    if name in states_disks.STATES:
        states_disks.STATES[name](conn, world)
    if name in ("ai_anthropic", "search_many", *TASTE):
        _ai_anthropic(conn, secret_key)
    if name == "ai_budget_near":
        # What has been spent was spent with a key.
        _set_secret(conn, "openai_api_key", "sk-e2e-openai", secret_key)
    if name == "search_many":
        states_viewer_screens.read_titles(conn, secret_key)
    # What the evictor's pass keeps of the disks.
    remember_disks(conn, library_disks(conn))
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

    queued: Download again was pressed (its History line is written) and the engine queued
    it. downloading: *percent* of it is fetched. ready: it is imported, in the library again
    and out of the queue. An evicted title is matched to its eviction; any other is a new one.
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
    # The year Plex and the made-up TMDB give a returned title.
    first = next((x.year for x in lib.SHOWS if x.title == show), 2018)
    year = first + int(season) - 1 if season else 2019
    key = str(90100 + zlib.crc32(title.encode()) % 900)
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
            service="sonarr" if season else "radarr",
            tmdb_id=None if season else tmdb,
            tvdb_id=tvdb if season else None,
            season_number=int(season) if season else None,
        )
        _download(world.engine, title, size, 0)
        return
    if stage == "downloading":
        _download(world.engine, title, size, max(percent, 1) / 100)
        return
    _land(world.engine, title, size)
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


def play(world: World, title: str, person: str) -> None:
    """Have Plex report *person* playing *title* (a film, or ``<show> · Season N``); an empty
    *title* stops everything playing."""
    if not title:
        world.playing = []
        return
    if title not in keys():
        raise ValueError(f"the library has no {title!r}")
    world.playing.append((title, person))
