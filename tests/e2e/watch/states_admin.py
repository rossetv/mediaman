"""The states that show Settings and Activity: two disks in each way they can stand, and three
days of events of made-up people.

The disks: Films alone on 4 TB; TV and Anime on one of 12 TB with 3.6 TB free. mediaman keeps
100 GB free. The library's titles are made as large as each state needs.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from tests.e2e.watch import library as lib
from tests.e2e.watch.library import GB

if TYPE_CHECKING:
    from tests.e2e.watch.states import World

ANIME_DISK = "/media/anime"
#: Folders that are on another's disk, so that the two read as one.
SHARED = {ANIME_DISK: lib.TV_DISK}

FILMS_TOTAL, SERIES_TOTAL, SERIES_FREE, KEEP_FREE = 4096, 12288, 3686, 100
#: GB of titles (that stay, that are reclaimable).
TV = (1058, 5700)
ANIME = (272, 1366)

#: Who the states add beside amy and bob, with each one's role.
PEOPLE = {"Maya": "viewer", "Theo": "viewer", "Nora": "admin", "Idris": "viewer"}
_PASSWORD = "Foxglove-Summer-by-the-ferry"
_MARK = "e2e-admin"

_HOME, _AWAY = "192.168.1.24", "203.0.113.57"
_DAYS = (lib.TODAY, "2026-12-11", "2026-12-10")


def restore(conn: sqlite3.Connection) -> None:
    """Take out what these states add that the next one would keep."""
    conn.execute(
        "DELETE FROM admin_users WHERE username IN (SELECT value FROM json_each(?))",
        (json.dumps(list(PEOPLE)),),
    )
    conn.execute("DELETE FROM settings WHERE key IN ('newsletter_last', 'newsletter_sent')")
    conn.execute("DELETE FROM engine_events WHERE ref LIKE ?", (f"{_MARK}%",))
    conn.execute("DELETE FROM engine_grabs WHERE tracking_id LIKE ?", (f"{_MARK}%",))
    conn.commit()


def _person(conn: sqlite3.Connection, name: str) -> None:
    from mediaman.domain.auth.password_hash import create_user

    conn.commit()
    create_user(conn, name, _PASSWORD, role=PEOPLE[name])


def nzbget_config(state: str) -> dict[str, str]:
    """What these states' NZBGet has beside the stand-in's: the category mediaman files each
    library under, and a folder they are all under."""
    from mediaman.platform.db.engine_schema import DEFAULT_CATEGORIES

    if state not in STATES:
        return {}
    names = enumerate(DEFAULT_CATEGORIES.values(), start=1)
    return {f"Category{n}.Name": name for n, name in names} | {"DestDir": "/data/downloads/done"}


def stand_in_folders(world: World) -> None:
    """Have the engine find every library folder there, usable and connected in these states:
    none of them exists on this machine."""
    from mediaman.domain.engine import health_check
    from mediaman.domain.engine.library import presence

    look, away = health_check._look, presence._away

    def found(delete_roots: list[str], path: str) -> tuple[bool, bool, bool, bool]:
        return (True, True, True, False) if world.state in STATES else look(delete_roots, path)

    def none_away(conn: sqlite3.Connection, folders: Iterable[str]) -> list[str]:
        return [] if world.state in STATES else away(conn, folders)

    health_check._look = found
    presence._away = none_away


# --- Settings ---------------------------------------------------------------------------------


def _resize(conn: sqlite3.Connection, keys: list[str], total_gb: float) -> None:
    """Make the titles *keys* take *total_gb* between them, each keeping its share."""
    ids = json.dumps(keys)
    held = conn.execute(
        "SELECT SUM(file_size_bytes) FROM media_items WHERE id IN (SELECT value FROM json_each(?))",
        (ids,),
    ).fetchone()[0]
    conn.execute(
        "UPDATE media_items SET file_size_bytes = CAST(file_size_bytes * ? AS INTEGER)"
        " WHERE id IN (SELECT value FROM json_each(?))",
        (total_gb * GB / held, ids),
    )


def _sizes(conn: sqlite3.Connection, films: tuple[int, int]) -> None:
    from tests.e2e.watch import states

    groups: dict[tuple[str, bool], list[str]] = {}
    for i, m in enumerate(lib.MOVIES):
        groups.setdefault(("films", m.status == "reclaimable"), []).append(states.movie_key(i))
    for j, s in enumerate(lib.SHOWS):
        for n in s.seasons:
            kind = "anime" if s.anime else "tv"
            may_go = s.status == "reclaimable" and n not in s.stuck
            groups.setdefault((kind, may_go), []).append(states.season_key(j, n))
    wanted = {"films": films, "tv": TV, "anime": ANIME}
    for (kind, may_go), keys in groups.items():
        stays, reclaimable = wanted[kind]
        if not films[1] and kind == "films":
            # Every film is kept, so they stay whatever their status was.
            continue
        _resize(conn, keys, reclaimable if may_go else stays)
    if not films[1]:
        _resize(conn, [states.movie_key(i) for i in range(len(lib.MOVIES))], films[0])


def _services(conn: sqlite3.Connection, world: World, secret_key: str, spent: float) -> None:
    """Mail to three people, two indexers, no OMDb, and Claude with a $10 limit."""
    from mediaman.domain.engine import config_store
    from mediaman.domain.mail.choices import set_choices
    from mediaman.domain.mail.newsletter.sent import write_last
    from tests.e2e.watch import states

    states._mail_setup(conn, secret_key, on=True)
    _person(conn, "Nora")
    for name in ("amy", "bob", "Nora"):
        states._email(conn, name, f"{name.lower()}@example.test")
        set_choices(conn, name, weekly=True, ready=True, updates=False)
    write_last(conn, (world.now() - timedelta(days=5), 3))
    conn.execute("DELETE FROM settings WHERE key = 'omdb_api_key'")
    config_store.add_indexer(
        conn, secret_key, name="Second indexer", base_url="http://indexer.test/second",
        api_key="k", now=lib.NOW,
    )  # fmt: skip
    states._set_secret(conn, "anthropic_api_key", "sk-ant-e2e", secret_key)
    states._set(conn, "ai_provider", "anthropic")
    states._set(conn, "anthropic_model", "claude-opus-5-5")
    states._set(conn, "ai_monthly_budget", "10")
    conn.execute(
        "INSERT INTO ai_usage (month, provider, calls, cost_usd) VALUES (?, 'anthropic', 9, ?)",
        (lib.NOW[:7], spent),
    )


def _settings_state(
    films_free: int,
    films: tuple[int, int],
    spent: float,
    *,
    eviction: str = "on",
    unread: bool = False,
) -> Callable[[sqlite3.Connection, World, str], None]:
    def add(conn: sqlite3.Connection, world: World, secret_key: str) -> None:
        from tests.e2e.watch import states

        states._set_up(conn, world)
        states._on_disk(conn)
        series = (SERIES_TOTAL, SERIES_FREE)
        world.folders.update(
            {
                lib.MOVIES_DISK: (FILMS_TOTAL, films_free, "yes"),
                lib.TV_DISK: (*series, "yes"),
                ANIME_DISK: (*series, "yes"),
            }
        )
        reading = (series[0] * GB, series[1] * GB)
        world.disks = {
            lib.MOVIES_DISK: "the folder cannot be read"
            if unread
            else (FILMS_TOTAL * GB, films_free * GB),
            lib.TV_DISK: reading,
            ANIME_DISK: reading,
        }
        folders = {"1": lib.MOVIES_DISK, "2": lib.TV_DISK, "3": ANIME_DISK}
        states._set(
            conn, "disk_thresholds", json.dumps({k: {"path": v} for k, v in folders.items()})
        )
        states._set(conn, "keep_free_gb", str(KEEP_FREE))
        states._set(conn, "eviction_mode", eviction)
        conn.execute(
            "UPDATE media_items SET file_path = replace(file_path, ?, ?) WHERE plex_library_id = 3",
            (f"{lib.TV_DISK}/", f"{ANIME_DISK}/"),
        )
        if not films[1]:
            for i, m in enumerate(lib.MOVIES):
                if m.status == "reclaimable":
                    states._keep(conn, world, states.movie_key(i))
        _sizes(conn, films)
        _services(conn, world, secret_key, spent)

    return add


# --- Activity ---------------------------------------------------------------------------------


def _title(
    conn: sqlite3.Connection,
    key: str,
    title: str,
    year: int,
    season: int | None = None,
) -> None:
    """A film, or with *season* a season of the show, for the plays to be of."""
    episodes = season and json.dumps([{"key": f"{key}-{n}", "number": n} for n in range(1, 9)])
    conn.execute(
        "INSERT INTO media_items (id, title, media_type, show_title, season_number,"
        " plex_library_id, plex_rating_key, show_rating_key, added_at, file_path,"
        " file_size_bytes, year, episode_keys, first_listed_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            key,
            title,
            "tv_season" if season else "movie",
            title if season else None,
            season,
            2 if season else 1,
            key,
            f"{key}-show" if season else None,
            "2026-11-01T12:00:00+00:00",
            f"{lib.TV_DISK if season else lib.MOVIES_DISK}/{title}",
            4 * GB,
            year,
            episodes,
            "2026-11-01T12:00:00+00:00",
        ),
    )


def _watched(
    conn: sqlite3.Connection, who: str, key: str, at: str, *, episode: int | None = None
) -> None:
    minutes = 48 if episode else 112
    conn.execute(
        "INSERT INTO watch_progress (username, rating_key, media_item_id, show_rating_key,"
        " position_s, duration_s, watched, updated_at) VALUES (?, ?, ?, ?, ?, ?, 1, ?)",
        (
            who,
            f"{key}-{episode}" if episode else key,
            key,
            f"{key}-show" if episode else None,
            minutes * 60,
            minutes * 60,
            at,
        ),
    )


def _utc(day: int, clock: str) -> str:
    """*clock* on the day *day* days before today, in this machine's zone, as it is stored: the
    browser beside it tells the days apart by that zone."""
    return datetime.fromisoformat(f"{_DAYS[day]}T{clock}:00").astimezone(UTC).isoformat()


def _came(
    conn: sqlite3.Connection,
    at: str,
    ref: str,
    kind: str,
    tmdb_id: int,
    title: str,
    *,
    what: str = "imported",
    episodes: tuple[tuple[int, int], ...] = (),
    replaced: bool = False,
    reason: str = "",
    quality: str = "WEBDL-1080p",
) -> None:
    conn.execute(
        "INSERT INTO engine_events (at, kind, ref, title_kind, tmdb_id, title, episodes,"
        " release_name, quality, replaced, retrying, reason)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            at,
            what,
            ref,
            kind,
            tmdb_id,
            title,
            json.dumps(episodes),
            f"{title.replace(' ', '.')}.{quality}",
            quality,
            replaced,
            what == "failed",
            reason,
        ),
    )


def _activity(conn: sqlite3.Connection, world: World, _secret_key: str) -> None:
    from mediaman.shared.audit import log_audit, security_event
    from mediaman.shared.deleted_media import record_deleted_media

    world.start_clock(_utc(0, "22:00"))
    # Only these events: the library's own are taken out, past the guard on the audit log.
    guard = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'trigger' AND name = 'audit_log_no_delete'"
    ).fetchone()[0]
    conn.execute("DROP TRIGGER audit_log_no_delete")
    conn.execute("DELETE FROM audit_log")
    conn.execute("DELETE FROM deleted_media")
    conn.execute(guard)
    for name in PEOPLE:
        _person(conn, name)

    def sign(day: int, clock: str, who: str, event: str, ip: str = _HOME, **detail: object) -> None:
        with world.at(_utc(day, clock)):
            security_event(conn, event=event, actor=who, ip=ip, detail=detail or None)

    def deed(
        day: int,
        clock: str,
        item: str,
        action: str,
        detail: str,
        *,
        who: str | None = None,
        gb: float | None = None,
    ) -> int:
        with world.at(_utc(day, clock)):
            return log_audit(conn, item, action, detail, actor=who, space_bytes=gb and int(gb * GB))

    def gone(
        day: int,
        clock: str,
        number: int,
        title: str,
        gb: float,
        *,
        room_for: str = "",
        season: int | None = None,
    ) -> None:
        audit_id = deed(
            day,
            clock,
            str(90000 + number),
            "evicted" if room_for else "deleted",
            f"for:{room_for}" if room_for else f"Deleted '{title}' [rk:{90000 + number}]",
            gb=gb,
        )
        record_deleted_media(
            conn,
            audit_id,
            media_type="tv_season" if season else "movie",
            tmdb_id=None if season else 9600 + number,
            tvdb_id=7600 + number if season else None,
            season_number=season,
            title=title,
        )

    _title(conn, "88001", "The Salt Road", 2023)
    _title(conn, "88002", "Cinder and Ash", 2021)
    _title(conn, "88003", "Harbour Nine", 2022)
    _title(conn, "88004", "Night Ferry", 2024, season=1)

    # Today.
    _watched(conn, "Maya", "88001", _utc(0, "21:48"))
    _watched(conn, "Theo", "88001", _utc(0, "21:46"))
    sign(0, "19:55", "Theo", "login.success", by="password", remembered=True)
    sign(0, "18:21", "Nora", "passkey.added", name="Kitchen tablet")
    sign(0, "18:20", "Nora", "reauth.granted", window_seconds=600)
    _came(
        conn, _utc(0, "17:30"), f"{_MARK}-lanterns", "movie", 9701, "Paper Lanterns",
        replaced=True, quality="WEBDL-2160p",
    )  # fmt: skip
    ref = f"{_MARK}-foxglove"
    deed(0, "14:31", "Foxglove Summer", "downloaded", "Added 'Foxglove Summer' by Maya", who="Maya")
    deed(
        0,
        "14:40",
        "Foxglove Summer",
        "copy_chosen",
        f"Chose a copy of 'Foxglove Summer': Foxglove.Summer.2024.1080p.WEB. [ref:{ref}]",
        who="Nora",
    )
    conn.execute(
        "INSERT INTO engine_grabs (tracking_id, kind, title_id, release_title, origin,"
        " state_since, created_at, updated_at) VALUES (?, 'movie', 9702,"
        " 'Foxglove.Summer.2024.1080p.WEB', 'manual', '', '', '')",
        (ref,),
    )
    _came(
        conn, _utc(0, "15:12"), ref, "movie", 9702, "Foxglove Summer",
        what="failed", reason="The file was damaged",
    )  # fmt: skip
    _came(conn, _utc(0, "16:05"), f"{ref}-next", "movie", 9702, "Foxglove Summer")
    sign(0, "13:30", "Theo", "logout", _AWAY)
    sign(0, "13:10", "Theo", "login.success", _AWAY, by="password", remembered=False)
    sign(0, "12:24", "Theo", "login.failed", _AWAY, reason="wrong_password")
    sign(0, "12:23", "Theo", "login.failed", _AWAY, reason="wrong_password")
    sign(0, "11:02", "Nora", "login.success", by="passkey")
    for episode, clock in ((4, "09:05"), (5, "09:53"), (6, "10:41")):
        _watched(conn, "Idris", "88004", _utc(0, clock), episode=episode)
    sign(0, "08:12", "Theo", "login.success", by="password", remembered=False)
    for number, (title, gb) in enumerate(
        (("Copper Lane", 18.2), ("The Long Coast", 9.4), ("Quiet Engines", 21.7), ("Sundial", 8.6))
    ):
        gone(0, "04:00", number, title, gb)

    # Yesterday.
    for who, clock in (("Nora", "22:31"), ("Idris", "22:30"), ("Theo", "22:28")):
        _watched(conn, who, "88004", _utc(1, clock), episode=3)
    _came(
        conn, _utc(1, "19:26"), f"{_MARK}-brightwater", "tv", 9703, "Brightwater",
        episodes=tuple((1, n) for n in range(1, 9)),
    )  # fmt: skip
    for number, (title, gb, season) in enumerate(
        (("Cobblestone Kings", 29.3, 2), ("Harrow Street", 14.2, 1), ("Windward", 20.5, None)),
        start=4,
    ):
        gone(1, "18:52", number, title, gb, room_for="Brightwater · Season 1", season=season)
    deed(1, "18:50", "Brightwater", "downloaded", "Added 'Brightwater' by Idris", who="Idris")
    deed(1, "17:15", "88003", "snoozed", "Kept 'Harbour Nine' forever", who="Nora")
    conn.execute(
        "INSERT INTO watch_progress (username, rating_key, media_item_id, position_s, duration_s,"
        " updated_at) VALUES ('Maya', '88002', '88002', 3840, 7860, ?)",
        (_utc(1, "16:40"),),
    )
    sign(1, "16:01", "Maya", "login.success", by="passkey")
    sign(1, "09:20", "Maya", "login.success", by="passkey")

    # The day before.
    sign(2, "20:02", "Nora", "settings.write", keys=["keep_free_gb"])
    _watched(conn, "Idris", "88003", _utc(2, "19:44"))
    sign(2, "18:05", "Idris", "login.success", by="password")
    sign(2, "18:03", "Nora", "logout")
    sign(2, "18:00", "Nora", "user.created", new_username="Idris", role="viewer")
    sign(2, "17:58", "Nora", "login.success", by="passkey")
    sign(2, "09:00", "", "newsletter.sent", ip="", sent_to=3)
    gone(2, "04:00", 7, "Low Orbit", 12.1)
    gone(2, "04:00", 8, "A Winter Post", 6.8)


#: Each takes the connection, the world and the secret key, after the library is seeded.
STATES: dict[str, Callable[[sqlite3.Connection, World, str], None]] = {
    "settings_well": _settings_state(1126, (993, 1800), 3.10),
    "settings_near": _settings_state(130, (1127, 2662), 8.60),
    "settings_full": _settings_state(130, (3789, 0), 8.60),
    "settings_off": _settings_state(60, (1127, 2662), 3.10, eviction="off"),
    "settings_unread": _settings_state(130, (1127, 2662), 3.10, unread=True),
    "activity": _activity,
}
