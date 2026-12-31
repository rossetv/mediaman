"""The states that show one household across Settings: its disks, downloads, people, TVs,
indexers, NZBGet and a day of events, and the ways each can go wrong. Every person is made up.

Each is the two disks of the Settings states (``states_admin``) at 21:52, with what a lived-in
home adds. ``/_watch/step`` mends what a broken one broke.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from typing import TYPE_CHECKING

from tests.e2e.watch import library as lib
from tests.e2e.watch import states_admin
from tests.e2e.watch.library import GB

if TYPE_CHECKING:
    from tests.e2e.watch.states import World

#: Who these states add beside amy, bob and Nora, and each one's address.
_PEOPLE = {"sam": "sam@example.test", "leo": None}
_PASSWORD = "Foxglove-Summer-by-the-ferry"
_TV_MARK = "e2e-household"
#: Each TV: its name, who it is paired with (the first paired it) and when it was last seen.
TVS = (
    ("Living room", ("amy", "bob", "Nora"), f"{lib.TODAY}T21:52:00+00:00"),
    ("Bedroom", ("amy",), "2026-12-11T22:10:00+00:00"),
    ("Kitchen tablet", ("Nora", "sam"), "2026-12-09T18:00:00+00:00"),
)
INDEXERS = ("Harbour Index", "Northgate")
#: The film the first TV plays, and who plays it there.
ON_TV = ("Quiet Engines", "bob")
RUNNING = "The Hollow Archive · Season 1"
QUEUED = "The Tin Lighthouse"
#: The film the films disk has no room for today, which bob asked for, and its GB.
HELD, _HELD_GB = lib.WAITING
READY = "Copper Sky"
EVICTED = lib.EVICTIONS[0]
# Free GB of the films disk: short of HELD's room; and short of what is kept free.
_FILMS_FREE, _FILMS_SHORT = 130, 60
_SPENT = 3.10
_UNREAD = "the folder cannot be read"
# The titles these states have told the fake TMDB of.
_known: list[tuple[str, int]] = []


def as_admin(state: str) -> str:
    """The name ``states_admin`` knows the disks and folders of *state* by."""
    return "settings_well" if state in STATES else state


def restore(conn: sqlite3.Connection, world: World) -> None:
    """Take out what these states add that the next one would keep, and every TV, however it
    was paired; and put back bob."""
    from mediaman.domain.engine.on_fire import SILENT_KEY
    from mediaman.domain.tv.players import get_players
    from tests.e2e.watch import tmdb

    for title in _known:
        tmdb._titles().pop(title, None)
    _known.clear()
    playing, world.tvs_on = world.tvs_on, set()
    paired = {token for (token,) in conn.execute("SELECT token_hash FROM tvs") if token}
    for token in playing | paired:
        get_players().forget(token, "unpaired")
    conn.execute("DELETE FROM tvs")
    conn.execute(
        "DELETE FROM admin_users WHERE username IN (SELECT value FROM json_each(?))",
        (json.dumps(list(_PEOPLE)),),
    )
    conn.execute("DELETE FROM engine_meta WHERE key = ? OR key LIKE 'client_seen:%'", (SILENT_KEY,))
    # bob keeps the id and the sessions he had, so that who is signed in as him still is.
    for table, row in world.removed:
        marks = ",".join("?" * len(row))
        conn.execute(
            f"INSERT INTO {table} ({','.join(row)}) VALUES ({marks})",  # nosec B608
            list(row.values()),
        )
    world.removed = []
    conn.commit()


def _clear_history(conn: sqlite3.Connection) -> None:
    """Forget everything that has happened to the library."""
    guard = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'trigger' AND name = 'audit_log_no_delete'"
    ).fetchone()[0]
    conn.execute("DROP TRIGGER audit_log_no_delete")
    for table in (
        "audit_log",
        "deleted_media",
        "eviction_facts",
        "eviction_days",
        "pruned_progress",
        "pruned_watches",
    ):
        conn.execute(f"DELETE FROM {table}")  # nosec B608 - names are this module's
    conn.execute(guard)


def _own_quality(conn: sqlite3.Connection) -> None:
    """Two titles with a quality of their own."""
    from tests.e2e.watch import states

    small = states._rules(
        conn, "Small files", "tv", cutoff_quality="WEBDL-720p", max_quality="Bluray-720p"
    )
    best = states._rules(
        conn, "Best picture", "movie", min_quality="Bluray-1080p", max_quality="Remux-2160p"
    )
    conn.execute(
        "UPDATE engine_quality_profiles SET for_titles = 1 WHERE id IN (?, ?)", (small, best)
    )
    states._title(conn, "tv", "Little Comet", 7100, profile_id=small)
    states._title(conn, "movie", "Blue Meridian", 6100, profile_id=best)


def _day(conn: sqlite3.Connection, world: World) -> None:
    """Who played what, what arrived, what went and what was kept, today and yesterday."""
    from mediaman.shared.audit import log_audit, security_event
    from tests.e2e.watch import states

    at = states_admin._utc
    keys = states.keys()
    _clear_history(conn)
    states._evict(conn, world, replace(EVICTED, at=at(0, "03:10")), states.evicted_key(0))
    for who in ("amy", "bob"):
        states_admin._watched(conn, who, keys["The Salt Merchant"], at(0, "21:31"))
    # What bob watched before, for his page.
    for day, title in enumerate(("The Blue Hour", "Lowlands", "Silver Fathom"), start=1):
        states_admin._watched(
            conn, "bob", keys[title], at(day, "20:05") if day < 3 else at(2, "18:00")
        )
    conn.execute(
        "INSERT INTO watch_progress (username, rating_key, media_item_id, position_s,"
        " duration_s, updated_at) VALUES ('leo', ?, ?, 1300, 6000, ?)",
        (keys["Orchard Hours"], keys["Orchard Hours"], at(1, "22:47")),
    )
    with world.at(at(0, "20:14")):
        security_event(conn, event="passkey.added", actor="Nora", ip="192.168.1.24")
    with world.at(at(1, "18:20")):
        log_audit(conn, keys["Glasswater"], "snoozed", "Kept 'Glasswater' forever", actor="Nora")
    states_admin._came(
        conn,
        at(0, "19:02"),
        f"{states_admin._MARK}-ready",
        "movie",
        states.title_ids(READY)[0] or 0,
        READY,
    )


def _posters(conn: sqlite3.Connection, secret_key: str) -> None:
    """Have the fake TMDB know each title on its way, so that it has a poster."""
    from mediaman.domain.library import catalog
    from mediaman.domain.library.metadata.tmdb import TmdbClient
    from tests.e2e.watch import states, tmdb

    wanted = [
        (states._engine_key(title)[0], title.partition(" · ")[0])
        for title in (RUNNING, HELD, QUEUED)
    ]
    client = TmdbClient.from_db(conn, secret_key)
    assert client is not None
    for kind, tmdb_id, name in (
        *((key.kind, key.tmdb_id, name) for key, name in wanted),
        ("movie", states.SEARCHED[1], states.SEARCHED[0]),
        *(("movie", tmdb_id, name) for name, tmdb_id, _ in states.CALENDAR),
    ):
        seasons = (1,) if kind == "tv" else None
        tmdb._titles()[kind, tmdb_id] = tmdb._Title(tmdb_id, name, 2026, seasons)
        _known.append((kind, tmdb_id))
        # Anew: another state may have been told there is no such title.
        catalog.details(client, kind, tmdb_id, anew=True)


def _downloads(conn: sqlite3.Connection, world: World, *, held: bool) -> None:
    """One downloading, one queued, one asked for and without room (today's limit holding the
    films disk, with *held*), one searched for, two not out yet and one just ready."""
    from mediaman.domain.downloads import requested
    from mediaman.domain.eviction import run
    from tests.e2e.watch import states

    states._searching(conn, world)
    states._download(world.engine, HELD, _HELD_GB, 0, INDEXERS[0])
    states._asked_by_viewer(conn, world, HELD)
    if held:
        at = states_admin._utc(0, "03:10")
        states._notice(
            conn,
            world,
            lib.MOVIES_DISK,
            "limit",
            f"for:{HELD}",
            at=at,
            need_gb=states_admin.KEEP_FREE + _HELD_GB - _FILMS_FREE,
            for_title=HELD,
            action="eviction_limit",
        )
        # Of the app's own today: 03:10 here may be the day before in its zone.
        run._count_evicted(conn, lib.MOVIES_DISK, lib.DAILY_LIMIT_GB * GB, world.now())
    states._download(world.engine, RUNNING, 24, 0.46, INDEXERS[1])
    states._download(world.engine, QUEUED, 11, 0, INDEXERS[0])
    # A title that is here is told only of an ask made before it came.
    ready = states.title_ids(READY)[0]
    assert ready is not None
    requested.record(conn, "bob", "movie", ready, world.now() - timedelta(hours=2))
    states.download(conn, world, READY, "ready")


def _tvs(conn: sqlite3.Connection, world: World) -> None:
    """Three TVs, the first answering and playing a film."""
    from mediaman.domain.tv.players import Choice, Play, get_players
    from tests.e2e.watch import states

    ids = dict(conn.execute("SELECT username, id FROM admin_users").fetchall())
    for n, (name, people, seen) in enumerate(TVS):
        tv_id = conn.execute(
            "INSERT INTO tvs (owner_id, kind, name, token_hash, created_at, last_seen_at)"
            " VALUES (?, 'page', ?, ?, ?, ?)",
            (ids[people[0]], name, f"{_TV_MARK}-{n}", "2026-11-01T12:00:00+00:00", seen),
        ).lastrowid
        conn.executemany(
            "INSERT INTO tv_people (tv_id, user_id, paired_at) VALUES (?, ?, ?)",
            [(tv_id, ids[who], "2026-11-02T12:00:00+00:00") for who in people[1:]],
        )
    conn.commit()

    title, who = ON_TV
    token = f"{_TV_MARK}-0"
    players = get_players()
    players.heard(token)
    play = Play(
        user=who,
        user_id=ids[who],
        rating_key=states.keys()[title],
        about={
            "title": title,
            "year": 2026,
            "season": None,
            "episode": None,
            "episode_title": None,
            "show_ref": None,
            "duration_s": 6000.0,
            "markers": [],
            "chapters": [],
        },
        choice=Choice(),
        start_s=1500,
        played_s=0,
        asked=players.now(),
        next_state="end",
    )
    players.begin(token, play, over=None)
    play.state, play.reported_at = "playing", players.now()
    # The server keeps hearing from it, or it would count as off within seconds.
    world.tvs_on = {token}


def _lived_in(
    conn: sqlite3.Connection,
    world: World,
    secret_key: str,
    *,
    films_free: int = _FILMS_FREE,
    eviction: str = "on",
) -> None:
    from mediaman.domain.auth.password_hash import create_user
    from mediaman.domain.engine import health_check
    from mediaman.domain.engine.indexers.status import IndexerStatusService
    from mediaman.domain.engine.live.config import DbStatusStore
    from mediaman.domain.engine.on_fire import _keep
    from tests.e2e.watch import states

    states_admin._settings_state(films_free, (1127, 2662), _SPENT, eviction=eviction)(
        conn, world, secret_key
    )
    world.start_clock(states_admin._utc(0, "21:52"))
    world.engine.advance(world.now() - states._at(lib.NOW))
    _own_quality(conn)
    for name, address in _PEOPLE.items():
        conn.commit()
        create_user(conn, name, _PASSWORD, role="viewer")
        conn.execute("UPDATE admin_users SET email = ? WHERE username = ?", (address, name))
    for old, new, until in (
        ("Indexer", INDEXERS[0], None),
        ("Second indexer", INDEXERS[1], "2027-02-09"),
    ):
        conn.execute(
            "UPDATE engine_indexers SET name = ?, expires_on = ? WHERE name = ?", (new, until, old)
        )
    answered = IndexerStatusService(DbStatusStore(lambda: conn), clock=world.now)
    for (indexer,) in conn.execute("SELECT id FROM engine_indexers").fetchall():
        answered.record_rss(indexer)
    client = conn.execute("SELECT id FROM engine_download_clients").fetchone()[0]
    health_check.keep(
        conn, f"client_seen:{client}", json.dumps({"ok_at": states_admin._utc(0, "21:30")})
    )
    _keep(conn, {"plex": False}, world.now())
    states._picks(conn, world)
    # The invitation to get to know them would open over every page.
    conn.execute("UPDATE admin_users SET taste_invite_seen_at = ?", (world.now().isoformat(),))
    _posters(conn, secret_key)
    _day(conn, world)
    _downloads(conn, world, held=eviction == "on")
    _tvs(conn, world)


def _nzbget(conn: sqlite3.Connection, world: World, secret_key: str) -> None:
    """NZBGet, which has worked before, does not answer."""
    from mediaman.domain.engine import read_cache
    from mediaman.domain.engine.api import CLIENT_NOT_ANSWERING, Health
    from mediaman.domain.engine.problems import Problem

    _lived_in(conn, world, secret_key)
    engine = world.engine
    since = world.now() - timedelta(minutes=22)
    problem = Problem(
        "nzbget_down", "stop", "get", "nzbget", CLIENT_NOT_ANSWERING, worked=True, since=since
    )
    engine.health = lambda: Health((problem.text,), (problem,))  # type: ignore[method-assign]
    world.down.add("nzbget")
    read_cache.forget_all()

    def answers(_conn: sqlite3.Connection) -> str:
        del engine.health
        world.down.discard("nzbget")
        read_cache.forget_all()
        return "NZBGet answers again"

    world.steps = [answers]


def _disk(conn: sqlite3.Connection, world: World, secret_key: str) -> None:
    """The films disk, read until 21:38, cannot be read."""
    from mediaman.domain.eviction import run
    from tests.e2e.watch import states

    _lived_in(conn, world, secret_key)
    read = world.disks[lib.MOVIES_DISK]
    world.disks[lib.MOVIES_DISK] = _UNREAD
    states._notice(
        conn,
        world,
        lib.MOVIES_DISK,
        "untrusted",
        _UNREAD,
        at=states_admin._utc(0, "21:38"),
        action="eviction_stopped",
    )

    def mended(conn: sqlite3.Connection) -> str:
        world.disks[lib.MOVIES_DISK] = read
        run._clear_notice(conn, lib.MOVIES_DISK)
        conn.commit()
        return "the films disk can be read again"

    world.steps = [mended]


def _plex(conn: sqlite3.Connection, world: World, secret_key: str) -> None:
    """Plex has not answered since this afternoon."""
    from mediaman.domain.engine.on_fire import _keep

    _lived_in(conn, world, secret_key)
    world.down.add("plex")
    _keep(conn, {"plex": True}, world.now() - timedelta(hours=4))

    def answers(conn: sqlite3.Connection) -> str:
        world.down.discard("plex")
        _keep(conn, {"plex": False}, world.now())
        return "Plex answers again"

    world.steps = [answers]


def _failed(conn: sqlite3.Connection, world: World, secret_key: str) -> None:
    """The queued film was fetched in part, and what came cannot be added."""
    from tests.e2e.watch import states

    _lived_in(conn, world, secret_key)
    ref = states._download(world.engine, QUEUED, 11, 0.4)
    world.engine.hold(ref, "no file's runtime could be read")


def _near(conn: sqlite3.Connection, world: World, secret_key: str) -> None:
    """The films disk is short of room and automatic eviction is off."""
    _lived_in(conn, world, secret_key, films_free=_FILMS_SHORT, eviction="off")


def _new(conn: sqlite3.Connection, world: World, secret_key: str) -> None:
    """Set up today: amy alone, the libraries empty, and nothing has happened yet."""
    from mediaman.domain.engine import current
    from tests.e2e.watch import states
    from tests.helpers.fake_engine import FakeEngine

    states._set_up(conn, world)
    films, series = states_admin.FILMS_TOTAL, states_admin.SERIES_TOTAL
    world.folders.update(
        {
            lib.MOVIES_DISK: (films, films - 40, "yes"),
            lib.TV_DISK: (series, series - 60, "yes"),
            states_admin.ANIME_DISK: (series, series - 60, "yes"),
        }
    )
    world.disks = {p: (total * GB, free * GB) for p, (total, free, _) in world.folders.items()}
    folders = {"1": lib.MOVIES_DISK, "2": lib.TV_DISK, "3": states_admin.ANIME_DISK}
    states._set(conn, "disk_thresholds", json.dumps({k: {"path": v} for k, v in folders.items()}))
    states._set(conn, "keep_free_gb", str(states_admin.KEEP_FREE))
    states._mail_setup(conn, secret_key, on=True)
    states._email(conn, "amy", "amy@example.test")
    states._set_secret(conn, "anthropic_api_key", "sk-ant-e2e", secret_key)
    states._set(conn, "ai_provider", "anthropic")
    states._set(conn, "anthropic_model", "claude-opus-5-5")
    states._set(conn, "ai_monthly_budget", "10")

    _clear_history(conn)
    for table in ("copy_checks", "scheduled_actions", "kept_shows", "media_items"):
        conn.execute(f"DELETE FROM {table}")  # nosec B608 - names are this function's
    # The person before their sessions, the order they go back in.
    for table in ("admin_users", "admin_sessions"):
        rows = conn.execute(f"SELECT * FROM {table} WHERE username = 'bob'").fetchall()  # nosec B608
        world.removed += [(table, dict(row)) for row in rows]
    for table, _ in reversed(world.removed):
        conn.execute(f"DELETE FROM {table} WHERE username = 'bob'")  # nosec B608
    world.engine = FakeEngine(
        now=world.now(),
        roots={"movie": lib.MOVIES_DISK, "tv": lib.TV_DISK, "anime": states_admin.ANIME_DISK},
    )
    current.publish(world.engine)
    world.bare = True


#: Each takes the connection, the world and the secret key, after the library is seeded.
STATES: dict[str, Callable[[sqlite3.Connection, World, str], None]] = {
    "household": _lived_in,
    "household_nzbget": _nzbget,
    "household_disk": _disk,
    "household_plex": _plex,
    "household_failed": _failed,
    "household_near": _near,
    "household_new": _new,
}
