"""The states that show several disks shared by every library.

Each disk is a folder of the state's own under ``World.disk_base``, mounted by a made-up mount
table, with a tiny file for each title; the sizes are made up, as everywhere in the stand-in. The
rows are what mediaman's own code writes, and the real routes answer. Plex and NZBGet are
stand-ins that act on those folders, and the server runs the disks' setup while a state adds one.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import requests

from tests.e2e.watch import library as lib
from tests.e2e.watch import states_admin, states_household
from tests.e2e.watch.library import GB

if TYPE_CHECKING:
    from tests.e2e.watch.states import World

KEEP_FREE = 20
#: The film and the show that ``title_away`` has on the disk that is away.
AWAY_FILM = "A Quiet Collision"
AWAY_SHOW = "Dockside"
#: The disk the states add, and what Plex calls it where it does not find it by mediaman's path.
NEW_DISK = "Garage"
PLEX_ALIAS = f"/mnt/{NEW_DISK}"

_KINDS = {"movie": "films", "tv": "tv", "anime": "anime"}
_LIBRARIES = {"movie": "1", "tv": "2", "anime": "3"}
_SHARE = {"movie": 0.4, "tv": 0.45, "anime": 0.15}


@dataclass(frozen=True)
class Spec:
    """A disk in GB: what is on it beside what is free."""

    name: str
    total: int
    free: int
    may_go: int
    other: int = 0

    @property
    def stays(self) -> int:
        return self.total - self.free - self.may_go - self.other


MEDIA = Spec("Media", 12288, 4286, 6405, 20)
ARCHIVE = Spec("Archive", 8192, 1920, 4683, 240)
PASSPORT = Spec("Passport", 3072, 300, 2204, 150)
FLASH = Spec("Flash", 1536, 150, 357)
FOUR = (MEDIA, ARCHIVE, PASSPORT, FLASH)
#: What each measured, in MB a second: one of each word the pages say for a speed.
_SPEEDS = {"Flash": 2500, "Passport": 690, "Media": 212, "Archive": 64}

#: What is on Passport: two kept films, and seven other titles with the show's two seasons.
_PASSPORT_FILMS = (
    "Kestrel Point",
    "Glasswater",
    AWAY_FILM,
    "The Blue Hour",
    "Lowlands",
    "Silver Fathom",
    "Orchard Hours",
)
_ON_FLASH = "Orbit Seven"
_CYCLE = ("Media", "Media", "Archive", "Media", "Flash", "Archive")

#: The disks a person can add, beside those in use: (name, total GB, free GB, writable).
_CANDIDATES = (
    (NEW_DISK, 8192, 8172, True),
    ("Shoebox", 500, 410, True),
    ("Old USB", 1024, 700, False),
)


# --- The folders, and the machine they stand for ----------------------------------------------


def _folder(world: World, disk: str) -> str:
    assert world.disk_base is not None, "only the stand-in server has folders for disks"
    return os.path.join(world.disk_base, disk)


def _mount_table(world: World, disks: list[str]) -> None:
    """A container's mount table with each of *disks* as a mount of its own."""
    from mediaman.platform.storage import mounts

    assert world.disk_base is not None
    table = Path(world.disk_base).parent / "mountinfo"
    lines = ["20 1 0:30 / / rw,relatime - overlay overlay rw"]
    for n, disk in enumerate(disks, start=31):
        point = _folder(world, disk).replace(" ", "\\040")
        lines.append(f"{n} 20 0:{n} /host/{n} {point} rw - ext4 /dev/disk{n} rw")
    table.write_text("".join(f"{line}\n" for line in lines))
    mounts._MOUNTINFO = str(table)


def clear(folder: str) -> None:
    """Remove *folder* and what is in it, the folders nobody may write to as well."""
    for found, _, _ in os.walk(folder):
        os.chmod(found, 0o755)
    shutil.rmtree(folder, ignore_errors=True)


def restore(conn: sqlite3.Connection, world: World) -> None:
    """Take out what these states add that the next one would keep."""
    from mediaman.platform.storage import mounts

    if world.disk_base is not None:
        clear(world.disk_base)
    mounts._MOUNTINFO = world.mountinfo
    world.devices, world.disk_sizes, world.plex_disks = {}, {}, None
    world.nzbget_disks, world.ticking = None, False
    world.release.set()
    conn.execute("DELETE FROM engine_meta WHERE key LIKE 'library_seen:%'")
    conn.commit()


def _put(path: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    Path(path).write_bytes(b"video")


# --- The library on the disks -----------------------------------------------------------------


def _disk_of(disks: tuple[Spec, ...]) -> tuple[dict[int, str], dict[int, str]]:
    """The disk each film and each show of the library is on, by its number in the library."""
    names = [d.name for d in disks]
    cycle = [n for n in _CYCLE if n in names] or names

    def place(titles: list[str], fixed: dict[str, str]) -> dict[int, str]:
        found, n = {}, 0
        for i, title in enumerate(titles):
            if fixed.get(title) in names:
                found[i] = fixed[title]
            else:
                found[i] = cycle[n % len(cycle)]
                n += 1
        return found

    films = dict.fromkeys(_PASSPORT_FILMS, "Passport") | {_ON_FLASH: "Flash"}
    return (
        place([m.title for m in lib.MOVIES], films),
        place([s.title for s in lib.SHOWS], {AWAY_SHOW: "Passport"}),
    )


def _size(
    conn: sqlite3.Connection, disks: tuple[Spec, ...], films: dict[int, str], shows: dict[int, str]
) -> None:
    """Make the titles on each disk as large as the disk says."""
    from tests.e2e.watch import states

    groups: dict[tuple[str, bool, str], list[str]] = {}
    for i, m in enumerate(lib.MOVIES):
        may_go = m.status == "reclaimable"
        groups.setdefault((films[i], may_go, "movie"), []).append(states.movie_key(i))
    for j, s in enumerate(lib.SHOWS):
        for n in s.seasons:
            may_go = s.status == "reclaimable" and n not in s.stuck
            kind = "anime" if s.anime else "tv"
            groups.setdefault((shows[j], may_go, kind), []).append(states.season_key(j, n))
    for disk in disks:
        for may_go, gb in ((True, disk.may_go), (False, disk.stays)):
            here = {k: v for k, v in groups.items() if k[:2] == (disk.name, may_go)}
            whole = sum(_SHARE[kind] for _, _, kind in here)
            for (_, _, kind), keys in here.items():
                states_admin._resize(conn, keys, gb * _SHARE[kind] / whole)


def _engine_rows(
    conn: sqlite3.Connection,
    roots: dict[tuple[str, str], tuple[int, str]],
    films: dict[int, str],
    shows: dict[int, str],
) -> None:
    """Each title as the engine holds it, its file in the folder of its disk."""
    from mediaman.domain.engine.library import store
    from tests.e2e.watch import states

    def size_of(key: str) -> int:
        row = conn.execute("SELECT file_size_bytes FROM media_items WHERE id = ?", (key,))
        return int(row.fetchone()[0])

    def set_path(key: str, path: str) -> None:
        conn.execute("UPDATE media_items SET file_path = ? WHERE id = ?", (path, key))

    for i, m in enumerate(lib.MOVIES):
        key = states.movie_key(i)
        root, folder = roots[films[i], "movie"]
        name = f"{m.title} ({m.year})"
        set_path(key, f"{folder}/{name}/{name}.mkv")
        _put(f"{folder}/{name}/{name}.mkv")
        movie = store.add_movie(
            conn, tmdb_id=5000 + i, title=m.title, now=lib.NOW, year=m.year,
            plex_library_id="1", root_folder_id=root, path=name,
        )  # fmt: skip
        store.add_movie_file(
            conn, movie, f"{name}.mkv", lib.NOW, size_bytes=size_of(key),
            quality_name="WEBDL-1080p", quality_known=1,
        )  # fmt: skip
    for j, s in enumerate(lib.SHOWS):
        kind = "anime" if s.anime else "tv"
        root, folder = roots[shows[j], kind]
        series = store.add_series(
            conn, tmdb_id=states.show_tmdb(7000 + j), tvdb_id=7000 + j, title=s.title,
            year=s.year, now=lib.NOW, plex_library_id=_LIBRARIES[kind], root_folder_id=root,
            path=s.title,
        )  # fmt: skip
        for n in s.seasons:
            key = states.season_key(j, n)
            # As a scan writes it: a season has its show's ids.
            conn.execute(
                "UPDATE media_items SET tmdb_id = ? WHERE id = ?",
                (states.show_tmdb(7000 + j), key),
            )
            set_path(key, f"{folder}/{s.title}/Season {n:02d}")
            store.add_season(conn, series, n)
            count = s.episodes_here(n)
            for e in range(1, count + 1):
                name = f"Season {n:02d}/{s.title} S{n:02d}E{e:02d}.mkv"
                _put(f"{folder}/{s.title}/{name}")
                episode = store.add_episode(conn, series, n, e, monitored=1)
                store.add_episode_file(
                    conn, episode, name, lib.NOW, size_bytes=size_of(key) // count,
                    quality_name="WEBDL-1080p", quality_known=1,
                )  # fmt: skip


def _disks(
    conn: sqlite3.Connection,
    world: World,
    disks: tuple[Spec, ...],
    *,
    shared: bool = True,
    candidates: bool = False,
) -> dict[str, int]:
    """*disks* holding the whole library, each with a folder for each kind; their ids by name."""
    from mediaman.domain.disks import measuring
    from mediaman.domain.engine import config_store
    from mediaman.domain.engine.importing.run import mark_root
    from mediaman.domain.engine.library import presence, store
    from tests.e2e.watch import states
    from tests.helpers.fake_plex import FakeMediaPlex

    conn.commit()
    mounted = [d.name for d in disks] + [c[0] for c in _CANDIDATES if candidates]
    _mount_table(world, mounted)
    _may_delete(world, mounted)
    ids: dict[str, int] = {}
    roots: dict[tuple[str, str], tuple[int, str]] = {}
    for disk in disks:
        base = _folder(world, disk.name)
        cursor = conn.execute(
            "INSERT INTO engine_disks (name, path, shared, speed, measured_at, added_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (disk.name, base, shared, _SPEEDS[disk.name] * 1_000_000, lib.NOW, lib.NOW),
        )
        ids[disk.name] = int(cursor.lastrowid or 0)
        conn.commit()
        world.disk_sizes[base] = (disk.total * GB, disk.free * GB)
        for kind, sub in _KINDS.items():
            path = f"{base}/{sub}"
            os.makedirs(path, exist_ok=True)
            root = store.add_root_folder(conn, kind, path, lib.NOW)
            conn.execute(
                "UPDATE engine_root_folders SET disk_id = ?, plex_library_id = ?, plex_path = ?"
                " WHERE id = ?",
                (ids[disk.name], _LIBRARIES[kind], path, root),
            )
            conn.commit()
            roots[disk.name, kind] = (root, path)
            world.disks[path] = world.disk_sizes[base]
            world.devices[path] = base

    # As adding a disk leaves them: each folder chosen, and so marked, while it is empty.
    presence.choose(conn, mark_root, [path for _, path in roots.values()])
    anime = states._rules(conn, "Anime", "tv", preferred_language="ja")
    for kind, profile in (
        ("movie", states._profile_id(conn, "1080p films")),
        ("tv", states._profile_id(conn, "1080p TV")),
        ("anime", anime),
    ):
        config_store.set_library_settings(
            conn,
            _LIBRARIES[kind],
            kind=kind,
            profile_id=profile,
            root_folder_id=roots[disks[0].name, kind][0],
        )
    home = {_LIBRARIES[kind]: {"path": roots[disks[0].name, kind][1]} for kind in _KINDS}
    states._set(conn, "disk_thresholds", json.dumps(home))
    states._set(conn, "keep_free_gb", str(KEEP_FREE))

    films, shows = _disk_of(disks)
    _size(conn, disks, films, shows)
    conn.commit()
    _engine_rows(conn, roots, films, shows)
    conn.commit()
    presence.note_seen(conn, mark_root)
    measuring.note_sizes(conn)
    _last_evicted(conn, world, roots[disks[0].name, "movie"][1])

    plex = FakeMediaPlex()
    plex.auto_empty = False
    for kind, plex_type, title in (
        ("movie", "movie", "Films"),
        ("tv", "show", "TV"),
        ("anime", "show", "Anime"),
    ):
        folders = [roots[d.name, kind][1] for d in disks]
        plex.add_section(_LIBRARIES[kind], plex_type, folders, title=title)
    world.plex_disks = plex
    return ids


def _last_evicted(conn: sqlite3.Connection, world: World, folder: str) -> None:
    """One title went last night, to keep the free amount on the disk of *folder*: the
    library's own history names folders that are no disk here."""
    from tests.e2e.watch import states

    states_household._clear_history(conn)
    gone = replace(lib.EVICTIONS[0], at=states_admin._utc(1, "03:10"), detail=f"keep_free:{folder}")
    states._evict(conn, world, gone, states.evicted_key(0))


def _set(conn: sqlite3.Connection, disk_id: int, **columns: Any) -> None:
    names = ", ".join(f"{c} = ?" for c in columns)
    conn.execute(f"UPDATE engine_disks SET {names} WHERE id = ?", (*columns.values(), disk_id))
    conn.commit()


def _may_delete(world: World, disks: list[str]) -> None:
    """Leave to delete on each of *disks*, its mount."""
    roots = [world.delete_roots, *(_folder(world, d) for d in disks)]
    os.environ["MEDIAMAN_DELETE_ROOTS"] = ":".join(roots)


def _clock(world: World, at: str) -> None:
    world.start_clock(at)


def _unplug(world: World, disk: str) -> None:
    base = _folder(world, disk)
    shutil.rmtree(base)
    for path, device in list(world.devices.items()):
        if device == base:
            del world.disks[path]


def _away(
    conn: sqlite3.Connection,
    world: World,
    disk_id: int,
    *,
    since: str,
    seconds: int,
    asked: bool = False,
    plex_sees: int = 0,
) -> None:
    _unplug(world, PASSPORT.name)
    _set(
        conn,
        disk_id,
        away_since=since,
        away_seconds=seconds,
        looked_at=world.now().isoformat(),
        asked_at=world.now().isoformat() if asked else None,
        plex_sees=plex_sees,
    )


def _move(
    conn: sqlite3.Connection,
    world: World,
    source: int,
    target: int,
    *,
    title: str,
    state: str,
    total: int,
    done: int = 0,
    why: str = "room",
) -> None:
    movie = conn.execute("SELECT id FROM engine_movies WHERE title = ?", (title,)).fetchone()
    now = world.now().isoformat()
    conn.execute(
        "INSERT INTO engine_moves (kind, title_id, from_disk, to_disk, why, state, bytes_total,"
        " bytes_done, asked_at, started_at, updated_at) VALUES ('movie', ?, ?, ?, ?, ?, ?, ?,"
        " ?, ?, ?)",
        (movie[0] if movie else 0, source, target, why, state, total, done, now, now, now),
    )
    conn.commit()


# --- The states -------------------------------------------------------------------------------


def _four(conn: sqlite3.Connection, world: World) -> dict[str, int]:
    return _disks(conn, world, FOUR)


def _one(conn: sqlite3.Connection, world: World) -> None:
    _disks(conn, world, (Spec("Media", 4096, 1126, 1800, 0),), shared=False)


def _small(conn: sqlite3.Connection, world: World) -> None:
    """Four disks as a household has them, so that each title is of a believable size."""
    disks = (
        Spec("Media", 1024, 230, 560, 20),
        Spec("Archive", 700, 160, 400, 30),
        Spec("Passport", 500, 90, 300, 10),
        Spec("Flash", 250, 40, 120),
    )
    _disks(conn, world, disks)


def _away_moving(conn: sqlite3.Connection, world: World) -> None:
    _clock(world, states_admin._utc(0, "21:52"))
    ids = _four(conn, world)
    _away(conn, world, ids["Passport"], since=states_admin._utc(0, "21:38"), seconds=840)
    _move(
        conn, world, ids["Flash"], ids["Media"], title=_ON_FLASH, state="copying",
        total=40 * GB, done=12 * GB,
    )  # fmt: skip


def _asked(conn: sqlite3.Connection, world: World) -> None:
    _clock(world, states_admin._utc(0, "21:52"))
    ids = _four(conn, world)
    _away(
        conn, world, ids["Passport"], since=states_admin._utc(0, "20:46"), seconds=3960, asked=True
    )


def _restart(conn: sqlite3.Connection, world: World) -> None:
    _clock(world, states_admin._utc(0, "21:52"))
    ids = _four(conn, world)
    _away(
        conn,
        world,
        ids["Passport"],
        since=states_admin._utc(0, "20:46"),
        seconds=0,
        asked=True,
        plex_sees=1,
    )


def _gone(conn: sqlite3.Connection, world: World) -> None:
    from mediaman.domain.disks import absence

    ids = _four(conn, world)
    _away(
        conn, world, ids["Passport"], since="2026-12-05T11:00:00+00:00", seconds=7 * 86400,
        asked=True,
    )  # fmt: skip
    absence.count_as_gone(conn, ids["Passport"])


def _emptying(conn: sqlite3.Connection, world: World) -> None:
    disks = (MEDIA, ARCHIVE, Spec("Passport", 3072, 1104, 1425, 120), FLASH)
    ids = _disks(conn, world, disks)
    _set(conn, ids["Passport"], state="emptying", emptying_at=world.now().isoformat())
    for state, total, done in (("done", 841, 841), ("copying", 120, 73)):
        _move(
            conn, world, ids["Passport"], ids["Media"], title=AWAY_FILM, state=state,
            total=total * GB, done=done * GB, why="emptying",
        )  # fmt: skip


def _moved_to_media(
    conn: sqlite3.Connection, world: World, ids: dict[str, int], stays: str = ""
) -> None:
    """Have all that was on Passport, but the film *stays*, be on Media now, as far as the
    library and the engine go."""
    base = _folder(world, "Passport")
    kept = f"{base}/films/{stays} ("
    for folder in (f"{base}/{sub}" for sub in _KINDS.values()):
        for entry in os.scandir(folder):
            if not entry.name.startswith(".") and not entry.path.startswith(kept):
                shutil.rmtree(entry.path)
    rows = conn.execute(
        "SELECT p.id AS passport, m.id AS media FROM engine_root_folders p"
        " JOIN engine_root_folders m ON m.kind = p.kind AND m.disk_id = ?"
        " WHERE p.disk_id = ?",
        (ids["Media"], ids["Passport"]),
    ).fetchall()
    for row in rows:
        for table in ("engine_movies", "engine_series"):
            conn.execute(
                f"UPDATE {table} SET root_folder_id = ? WHERE root_folder_id = ? AND title != ?",
                (row["media"], row["passport"], stays),
            )
    conn.execute(
        "UPDATE media_items SET file_path = replace(file_path, ?, ?) WHERE title != ?",
        (base + "/", _folder(world, "Media") + "/", stays),
    )
    conn.commit()
    moved = PASSPORT.total - PASSPORT.free - PASSPORT.other
    _resize_disk(world, "Media", MEDIA.total, MEDIA.free - moved)


def _resize_disk(world: World, disk: str, total: int, free: int) -> None:
    base = _folder(world, disk)
    world.disk_sizes[base] = (total * GB, free * GB)
    for sub in _KINDS.values():
        world.disks[f"{base}/{sub}"] = world.disk_sizes[base]


def _empty(conn: sqlite3.Connection, world: World) -> None:
    ids = _four(conn, world)
    _moved_to_media(conn, world, ids)
    _resize_disk(world, "Passport", PASSPORT.total, PASSPORT.total - 1)
    _set(conn, ids["Passport"], state="empty")


def _left(conn: sqlite3.Connection, world: World) -> None:
    """All that can be moved off Passport has been: a film that cannot be read stays, and a
    video that is no title's."""
    ids = _four(conn, world)
    _moved_to_media(conn, world, ids, AWAY_FILM)
    base = _folder(world, "Passport")
    _put(f"{base}/films/Holiday 2019/Holiday 2019.mkv")
    now = world.now().isoformat()
    _set(conn, ids["Passport"], state="emptying", emptying_at=now)
    movie, file_id, size = conn.execute(
        "SELECT m.id, f.id, f.size_bytes FROM engine_movies m JOIN engine_movie_files f"
        " ON f.id = m.file_id WHERE m.title = ?",
        (AWAY_FILM,),
    ).fetchone()
    path = conn.execute(
        "SELECT path FROM engine_file_places WHERE kind = 'movie' AND file_id = ?", (file_id,)
    ).fetchone()[0]
    _move(
        conn, world, ids["Passport"], ids["Media"], title=AWAY_FILM, state="done",
        total=1800 * GB, done=1800 * GB, why="emptying",
    )  # fmt: skip
    conn.execute(
        "INSERT INTO engine_moves (kind, title_id, from_disk, to_disk, why, state, files,"
        " bytes_total, asked_at, updated_at, error) VALUES ('movie', ?, ?, ?, 'emptying',"
        " 'failed', ?, ?, ?, ?, 'unread')",
        (
            movie,
            ids["Passport"],
            ids["Media"],
            json.dumps([{"file_id": file_id, "from": path, "size": size}]),
            size,
            now,
            now,
        ),
    )
    conn.commit()
    _resize_disk(world, "Passport", PASSPORT.total, PASSPORT.total - size // GB - 1)


def _full(conn: sqlite3.Connection, world: World) -> None:
    """Media holds more than the others have room for, and little of it must stay."""
    disks = (
        Spec("Media", 12288, 2571, 9429, 20),
        Spec("Archive", 8192, 1600, 5120, 240),
        Spec("Passport", 3072, 900, 1650, 150),
        Spec("Flash", 1536, 450, 750),
    )
    _disks(conn, world, disks)


def _errors(conn: sqlite3.Connection, world: World) -> None:
    _four(conn, world)
    _fail(conn, world, "Archive")


def _fail(conn: sqlite3.Connection, world: World, disk: str) -> None:
    now = world.now().isoformat()
    conn.execute(
        "UPDATE engine_disks SET bad_since = ?, errors = ? WHERE name = ?",
        (now, json.dumps([{"at": now, "code": "EIO"}] * 2), disk),
    )
    conn.commit()


def _failing(
    state: Callable[[sqlite3.Connection, World], None],
) -> Callable[[sqlite3.Connection, World], None]:
    """*state*, with Passport giving errors as well."""

    def failing(conn: sqlite3.Connection, world: World) -> None:
        state(conn, world)
        _fail(conn, world, "Passport")

    return failing


def _title_away(conn: sqlite3.Connection, world: World) -> None:
    _clock(world, states_admin._utc(0, "21:52"))
    ids = _four(conn, world)
    _away(conn, world, ids["Passport"], since=states_admin._utc(0, "21:40"), seconds=720)
    _begun_before(conn)
    _let_engine_ask(world)


def _begun_before(conn: sqlite3.Connection) -> None:
    """Both people left the film and an episode of the show halfway, earlier that evening."""
    from tests.e2e.watch import states

    keys = states.keys()
    season = keys[f"{AWAY_SHOW} · Season 1"]
    for who in ("amy", "bob"):
        states._progress(conn, keys[AWAY_FILM], None, "2026-12-12T20:00:00", done=0.4, who=who)
        states._progress(
            conn, f"{season}02", keys[AWAY_SHOW], "2026-12-12T19:00:00", done=0.5, who=who
        )


def _let_engine_ask(world: World) -> None:
    """The stand-in engine keeps its own word of what it holds, which a press that lets go of a
    file does not reach: without this it answers that the title is there already."""
    from tests.e2e.watch import states

    world.engine.forget_files(states._engine_key(AWAY_FILM)[0])
    show = states._engine_key(f"{AWAY_SHOW} · Season 1")[0]
    world.engine.forget_files(show)
    # Its episodes are asked for one by one, which the engine refuses of an evicted season.
    world.engine.set_wanted(show, True, search=False)
    world.engine.set_wanted(show, False)


def _add(
    *, leave: bool = True, plex: str = "", busy: bool = False, paused: bool = False
) -> Callable[[sqlite3.Connection, World], None]:
    def state(conn: sqlite3.Connection, world: World) -> None:
        from tests.unit.domain.engine.clients.test_nzbget_setup import StandInNzbget

        _disks(conn, world, FOUR, candidates=True)
        for name, total, free, writable in _CANDIDATES:
            base = _folder(world, name)
            os.makedirs(base, exist_ok=True)
            world.disk_sizes[base] = (total * GB, free * GB)
            if not writable:
                os.chmod(base, 0o555)
        if not leave:
            # Leave to delete on the disks in use, and none on a new one.
            _may_delete(world, [d.name for d in FOUR])
        world.nzbget_disks = _Nzbget(StandInNzbget)
        if plex:
            _plex_trouble(world, plex)
        if busy:
            world.nzbget_disks.nzbget.queue = [{"NZBID": 1, "Status": "DOWNLOADING"}]
            _begin(conn, _folder(world, NEW_DISK))
        if paused:
            world.nzbget_disks.nzbget.status["PostPaused"] = True
            _begin(conn, _folder(world, NEW_DISK))
        world.ticking = True

    return state


def _begin(conn: sqlite3.Connection, path: str) -> None:
    """Add the disk at *path*, and take its setup as far as it goes."""
    from mediaman.domain.disks import adding
    from mediaman.domain.engine.live.config import build_download_setup

    conn.commit()
    adding.begin(conn, path, NEW_DISK)
    setup = build_download_setup(conn, os.environ["MEDIAMAN_SECRET_KEY"])
    assert setup is not None
    adding.carry_on(conn, adding._plex(conn), setup.client)


class _Nzbget:
    """The stand-in NZBGet of the client's own tests, asked as the server's fakes are."""

    def __init__(self, stand_in: Callable[..., Any]) -> None:
        self.answer: Callable[..., requests.Response]
        self.nzbget = stand_in(self, _response)

    def handler(self, answer: Callable[..., requests.Response]) -> None:
        self.answer = answer


def _response(
    status: int = 200, json_data: object = None, content: bytes | None = None
) -> requests.Response:
    answer = requests.Response()
    answer.status_code = status
    answer.raw = io.BytesIO(json.dumps(json_data).encode() if content is None else content)
    return answer


def _plex_trouble(world: World, how: str) -> None:
    """Plex either takes until the next state to look for a folder (``waits``), or has the new
    disk under ``PLEX_ALIAS`` alone (``alias``)."""
    plex = world.plex_disks
    assert plex is not None
    real = _folder(world, NEW_DISK)
    read = plex._read

    def trouble(path: str, first: dict[str, str]) -> Any:
        import base64
        from xml.etree.ElementTree import Element, SubElement, tostring

        if not path.startswith("/services/browse"):
            return read(path, first)
        above = base64.b64decode(path.removeprefix("/services/browse/")).decode()
        if how == "waits":
            world.release.wait(120)
            return read(path, first)
        if above == real or above.startswith(real + "/"):
            return 200, tostring(Element("MediaContainer"))
        if above != PLEX_ALIAS and not above.startswith(PLEX_ALIAS + "/"):
            return read(path, first)
        here = real + above.removeprefix(PLEX_ALIAS)
        root = Element("MediaContainer")
        for name in sorted(os.listdir(here)) if os.path.isdir(here) else ():
            SubElement(root, "Path", path=f"{above}/{name}", title=name)
        return 200, tostring(root)

    plex._read = trouble  # type: ignore[method-assign]
    if how == "waits":
        world.release.clear()


#: Each takes the connection and the world, after the library is seeded.
STATES: dict[str, Callable[[sqlite3.Connection, World], object]] = {
    "disks_one": _one,
    "disks_four": _four,
    "disks_small": _small,  # as disks_four, with disks of a household's size
    "disks_away_moving": _away_moving,
    "disks_asked": _asked,
    "disks_restart": _restart,  # a disk that Plex reads and mediaman does not
    "disks_gone": _gone,
    "disks_emptying": _emptying,
    "disks_empty": _empty,
    "disks_left": _left,
    "disks_full": _full,
    "disks_errors": _errors,
    "disks_errors_emptying": _failing(_emptying),
    "disks_errors_empty": _failing(_empty),
    "disks_add": _add(),
    "disks_add_working": _add(plex="waits"),
    "disks_add_nzbget": _add(busy=True),  # added, and waiting for NZBGet to be idle
    "disks_add_paused": _add(paused=True),  # the same, for a pause that a person has to end
    "disks_add_plex_fails": _add(plex="alias"),
    "disks_add_no_leave": _add(leave=False),
    "title_away": _title_away,
}
