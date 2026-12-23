"""The write side of the engine API: each function changes the engine tables as the matching
``Engine`` method says, and refuses unless the engine is on.

In shadow the engine searches and records but changes nothing a person asked for, so every
function here raises ``EngineUnavailable`` first, before it reads anything. Things that live
elsewhere are handed in: the download client and path mapping, the metadata sources, and the
search runner's calls. A download's ref is its tracking id.
"""

from __future__ import annotations

import contextlib
import functools
import json
import logging
import os
import posixpath
import sqlite3
from collections.abc import Callable, Collection, Mapping
from datetime import datetime
from typing import TYPE_CHECKING, Any

from mediaman.domain.engine import config_store, failures, state
from mediaman.domain.engine.api import (
    STOPPED,
    UNWANTED,
    Added,
    AddOutcome,
    AlreadyImporting,
    EngineUnavailable,
    EpisodeRef,
    Evicted,
    Kind,
    Landing,
    MediaFile,
    Overrides,
    RoomLeft,
    TakesAFilesPlace,
    TitleKey,
    UnknownDownload,
    UnknownTitle,
)
from mediaman.domain.engine.clients.base import DownloadClientError
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.importing import cleanup, naming
from mediaman.domain.engine.importing.run import (
    CANNOT_MARK,
    DISK_AWAY,
    FINISH_AWAY,
    USED,
    disk_is_away,
    folder_owners,
    is_not_placed,
    kept_folders,
    waits_for_disk,
)
from mediaman.domain.engine.library import asking, namesakes, of_others, store, wanted
from mediaman.domain.engine.library.namesakes import FILMS_NOT_THERE_SQL, NOT_THERE_SQL
from mediaman.domain.engine.live import reads, unwritten
from mediaman.domain.engine.metadata.tmdb import TmdbError, TmdbNotFoundError
from mediaman.domain.engine.metadata.types import MovieInfo, SeriesInfo
from mediaman.domain.engine.reasons import plain_reason
from mediaman.domain.engine.release.series_type import series_type_of
from mediaman.platform.db import write_transaction

if TYPE_CHECKING:
    from mediaman.domain.engine.clients.base import DownloadClient
    from mediaman.domain.engine.clients.path_mapping import PathMapper
    from mediaman.domain.engine.gate import EngineMode
    from mediaman.domain.engine.metadata.numbering import RefreshPlan
    from mediaman.domain.engine.metadata.refresh import RefreshSources

logger = logging.getLogger(__name__)

#: Refreshes one new title's episodes and details: (conn, kind, title id, now, sources).
RefreshTitle = Callable[
    [sqlite3.Connection, str, int, datetime, "RefreshSources"], "RefreshPlan | None"
]
#: Removes cancelled jobs from the download client, on the connection of the thread that runs it.
Removal = Callable[[sqlite3.Connection], object]
#: Starts a search a person asked for.
Press = Callable[[Unit], object]
#: Grabs the next release for a unit, or queues a search when none is taken. The ids are the
#: episodes (or the movie) whose files the download was replacing.
NextRelease = Callable[[Unit, frozenset[int]], object]

_TABLE: dict[Kind, str] = {"tv": "engine_series", "movie": "engine_movies"}
_STORE_KIND: dict[Kind, str] = {"tv": "series", "movie": "movie"}
_FINISHED = ("imported", "failed", "cancelled")


def _require_on(mode: EngineMode) -> None:
    if mode != "on":
        raise EngineUnavailable(f"the engine is {mode}, so it changes nothing yet")


# === Finding what a call is about ===


def _find(conn: sqlite3.Connection, key: TitleKey) -> sqlite3.Row | None:
    row: sqlite3.Row | None = conn.execute(
        f"SELECT * FROM {_TABLE[key.kind]} WHERE tmdb_id = ?", (key.tmdb_id,)
    ).fetchone()
    return row


def _tracked(conn: sqlite3.Connection, key: TitleKey) -> sqlite3.Row:
    row = _find(conn, key)
    if row is None:
        raise UnknownTitle(f"{key} is not tracked")
    return row


def _seasons_of(conn: sqlite3.Connection, series_id: int) -> set[int]:
    rows = conn.execute(
        "SELECT season_number FROM engine_seasons WHERE series_id = ?", (series_id,)
    )
    return {r[0] for r in rows}


def _scope(
    conn: sqlite3.Connection,
    key: TitleKey,
    row: sqlite3.Row,
    seasons: frozenset[int] | None,
    *,
    specials: bool,
) -> frozenset[int]:
    """The seasons a call covers: those given, else every one the show has (Specials only when
    *specials*). Empty for a movie. ValueError for seasons given for a movie, or one the show
    lacks."""
    if key.kind == "movie":
        if seasons is not None:
            raise ValueError("a movie has no seasons")
        return frozenset()
    have = _seasons_of(conn, row["id"])
    if seasons is None:
        return frozenset(have if specials else have - {0})
    if missing := seasons - have:
        raise ValueError(f"no season {sorted(missing)} of {key}")
    return seasons


def _units(key: TitleKey, row: sqlite3.Row, seasons: Collection[int]) -> list[Unit]:
    if key.kind == "movie":
        return [Unit("movie", row["id"], None)]
    return [Unit("tv", row["id"], s) for s in sorted(seasons)]


def _press(press: Press, units: list[Unit]) -> None:
    for unit in units:
        try:
            press(unit)
        except Exception:
            # What was asked for is written; the planner searches for it on its own.
            logger.exception("starting a search for %s failed", unit)


# === Downloads ===


def _stop_grabs(
    conn: sqlite3.Connection,
    grab_ids: Collection[int],
    now: str,
    reason: str,
    *,
    client: DownloadClient | None,
    mapper: PathMapper,
    later: Callable[[Removal], None] | None = None,
) -> list[int]:
    """Cancel these grabs and remove their jobs from the client (when there is one), which
    *later* is handed to do when given, so the caller does not wait for it. A grab
    still being sent is cancelled too: the grabber then never sends it, and takes back out a
    send that landed. One being imported cannot be cancelled from here once a file of it goes in,
    nor one an import took meanwhile: its id is returned, with nothing of it touched."""
    left: list[int] = []
    removable: list[str] = []
    for grab_id in grab_ids:
        row = state.get_grab(conn, grab_id)
        if row is None:
            continue
        if row["state"] == "importing":
            if state.cancel_waiting_import(conn, grab_id, now, error=reason):
                removable.append(row["tracking_id"])
            else:
                left.append(grab_id)
            continue
        if "cancelled" not in state.GRAB_TRANSITIONS[row["state"]]:
            continue
        try:
            # The row first: once cancelled, no import can start on the job removed below.
            state.set_grab_state(conn, grab_id, "cancelled", now, error=reason)
        except ValueError:
            left.append(grab_id)
            continue
        marks = ", ".join("?" for _ in state.IMPORT_STEPS[:-1])
        started = conn.execute(
            f"SELECT 1 FROM engine_import_steps WHERE grab_id = ? AND step IN ({marks}) LIMIT 1",
            (grab_id, *state.IMPORT_STEPS[:-1]),
        ).fetchone()
        if started is None:
            removable.append(row["tracking_id"])
        else:
            logger.info("the job of cancelled grab %s is kept until its import stops", grab_id)
    if client is not None:
        remove = functools.partial(
            _remove_jobs, client=client, tracking_ids=removable, mapper=mapper
        )
        if later is None:
            remove(conn)
        else:
            later(remove)
    return left


def _remove_jobs(
    conn: sqlite3.Connection,
    *,
    client: DownloadClient,
    tracking_ids: list[str],
    mapper: PathMapper,
) -> bool:
    """Remove each job with its folder; whether every one of them went."""
    removed = cleanup.remove_jobs(client, tracking_ids, mapper=mapper, titles=folder_owners(conn))
    all_gone = True
    for tracking, done in removed.items():
        if done.outcome not in (cleanup.Outcome.REMOVED, cleanup.Outcome.ALREADY_GONE):
            all_gone = False
            logger.warning(
                "the job %s was kept after its grab was cancelled: %s", tracking, done.detail
            )
    return all_gone and bool(tracking_ids)


def _download(conn: sqlite3.Connection, ref: str, *, kept: bool = False) -> sqlite3.Row:
    """The grab with this ref, if it can still be stopped; *kept* asks for one kept only for a
    video nobody could place, which is no download any more."""
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM engine_grabs WHERE tracking_id = ? ORDER BY id DESC LIMIT 1", (ref,)
    ).fetchone()
    if (
        row is None
        or row["state"] in _FINISHED
        or is_not_placed(row["state"], row["last_error"]) is not kept
    ):
        raise UnknownDownload(f"no download {ref}")
    if row["state"] == "importing" and not state.import_waits(conn, row["id"]):
        raise AlreadyImporting(f"{ref} is being imported")
    return row


def cancel(
    conn: sqlite3.Connection,
    mode: EngineMode,
    ref: str,
    *,
    now: datetime,
    client: DownloadClient | None,
    mapper: PathMapper,
) -> None:
    """Stop this download; what it was for stays wanted."""
    _require_on(mode)
    row = _download(conn, ref)
    left = _stop_grabs(
        conn, [row["id"]], now.isoformat(), "cancelled by request", client=client, mapper=mapper
    )
    if left:
        raise AlreadyImporting(f"{ref} is being imported")


def use_kept(
    conn: sqlite3.Connection,
    mode: EngineMode,
    ref: str,
    *,
    replace: Collection[int],
    now: datetime,
    client: DownloadClient | None,
    mapper: PathMapper,
    short: bool = False,
) -> None:
    """Have this download kept in doubt imported, as a person said that it is its title's, *short*
    of room to begin with. What else is on its way for no more than it holds is stopped first."""
    _require_on(mode)
    row = _download(conn, ref, kept=True)
    slots = state.grab_slots(conn, row["id"])
    film = row["kind"] == "movie"
    if store.is_evicted(
        conn, episode_ids=() if film else slots, movie_id=row["title_id"] if film else None
    ):
        raise Evicted(f"the title of {ref} was evicted")
    kept = reads.kept_copy(conn, row)
    if kept is None or not kept.videos:
        raise UnknownDownload(f"nothing of {ref} can be used")
    if not set(kept.replaces) <= set(replace):
        raise TakesAFilesPlace(f"the title of {ref} has a file nobody was told of")
    marks = ", ".join("?" for _ in slots)
    others = conn.execute(
        "SELECT DISTINCT g.id, g.state, g.used FROM engine_grab_items i JOIN engine_grabs g"
        " ON g.id = i.grab_id WHERE i.active = 1 AND g.id != ? AND g.kind = ?"
        f" AND COALESCE(i.movie_id, i.episode_id) IN ({marks})",
        (row["id"], row["kind"], *slots),
    ).fetchall()
    stop = [o["id"] for o in others if state.grab_slots(conn, o["id"]) <= slots]

    def stays(other: sqlite3.Row) -> bool:
        # One that a person chose before is theirs, though its disk may be away and nothing begun.
        # One that only waits for who watches the file there can still be stopped.
        goes = other["id"] in stop and state.import_waits(conn, other["id"])
        return bool(other["used"]) or (other["state"] == "importing" and not goes)

    if any(map(stays, others)):
        raise AlreadyImporting(f"another copy than {ref} is being imported")
    if _stop_grabs(conn, stop, now.isoformat(), STOPPED, client=client, mapper=mapper):
        raise AlreadyImporting(f"another copy than {ref} is being imported")
    at = now.isoformat()
    if not state.use_kept(conn, row["id"], at, why=USED, replace=replace, short=short):
        raise UnknownDownload(f"no download {ref}")


def _lacking(conn: sqlite3.Connection, grab: sqlite3.Row) -> of_others.Other:
    """The show the kept download *grab* is of, which wants it and has no file of it."""
    other = of_others.of_others(conn, [grab]).get(grab["id"])
    if other is None or not other.lacks:
        raise UnknownDownload(f"no show lacks {grab['tracking_id']}")
    return other


def give_kept(conn: sqlite3.Connection, mode: EngineMode, ref: str, *, now: datetime) -> None:
    """Keep this download for the show it is of, which lacks it: to be used there next."""
    _require_on(mode)
    row = _download(conn, ref, kept=True)
    other = _lacking(conn, row)
    ours = namesakes.load_show(conn, row["title_id"])
    head, stop, _why = str(row["last_error"]).partition("): ")
    why = f"{head}{stop}it was kept for {ours.label}" if ours else row["last_error"]
    episodes = of_others.episodes_at(conn, other)
    if not state.hand_over(
        conn, row["id"], other.show.series_id or 0, episodes, now.isoformat(), why=why
    ):
        raise UnknownDownload(f"no download {ref}")


def remove_others(
    conn: sqlite3.Connection, mode: EngineMode, refs: Collection[str], *, now: datetime
) -> int:
    """Let go those of these kept downloads that are of a show which has a file of each on its disk,
    each looked at just before; how many. The watcher removes their folders, and one not come to
    when mediaman stops is still kept, and asked about."""
    _require_on(mode)
    rows, gone = [], 0
    for ref in refs:
        with contextlib.suppress(UnknownDownload, AlreadyImporting):
            rows.append(_download(conn, ref, kept=True))
    others = of_others.of_others(conn, rows)
    for row in rows:
        other = others.get(row["id"])
        file = json.loads(row["kept_file"] or "{}").get("file") or ""
        if other is None or not of_others.still_has(conn, other, file):
            continue
        with contextlib.suppress(ValueError):  # a person said something else of it meanwhile
            state.set_grab_state(
                conn, row["id"], "cancelled", now.isoformat(), error="removed by request",
                held_as=row["last_error"],
            )  # fmt: skip
            gone += 1
    return gone


def room_for_kept(
    conn: sqlite3.Connection, ref: str, now: datetime, *, given: bool = False
) -> RoomLeft:
    """``Engine.room_for_kept``. It reads the disks."""
    # Imported here: what they read leads back to this module.
    from mediaman.domain.engine.search import wishes
    from mediaman.domain.eviction.forecast import room_left

    grab = _download(conn, ref, kept=True)
    other = _lacking(conn, grab) if given else None
    unit = Unit(grab["kind"], other.show.series_id or 0 if other else grab["title_id"])
    table = "engine_movies" if unit.kind == "movie" else "engine_series"
    title = conn.execute(
        f"SELECT t.tmdb_id, t.title, r.path AS root, t.path FROM {table} t"  # nosec B608
        " JOIN engine_root_folders r ON r.id = t.root_folder_id WHERE t.id = ?",
        (unit.title_id,),
    ).fetchone()
    if title is None:
        return "unknown"
    root, into = title["root"], posixpath.join(title["root"], title["path"] or "")
    came = next((at for at, by in kept_folders(conn).items() if ref in by.get("by", ())), None)
    if came is not None and unwritten.is_moved(came, into):
        return "enough"
    size = json.loads(grab["kept_file"] or "{}").get("bytes") or grab["size_bytes"] or 0
    uses = (unwritten.to_copy(root, size),)
    slots = set(of_others.episodes_at(conn, other)) if other else state.grab_slots(conn, grab["id"])
    use = wishes.beside_old_files(conn, unit, slots, root, uses)[0]
    key = TitleKey(unit.kind, title["tmdb_id"])
    return room_left(conn, Landing(ref, key, title["title"], into, size), use, now)


def remove_kept(
    conn: sqlite3.Connection,
    mode: EngineMode,
    ref: str,
    *,
    now: datetime,
    client: DownloadClient | None,
    mapper: PathMapper,
) -> bool:
    """Drop this kept download with its folder; whether the folder has gone now, or is another
    download's too, which it goes with. Where the client lists it no more, the folder is left to
    the watcher and this is False."""
    _require_on(mode)
    row = _download(conn, ref, kept=True)
    removals: list[Removal] = []
    _stop_grabs(
        conn,
        [row["id"]],
        now.isoformat(),
        "removed by request",
        client=client,
        mapper=mapper,
        later=removals.append,
    )
    gone = [removal(conn) for removal in removals]
    named = cleanup.letters(row["release_title"])
    if any(cleanup.letters(other.title) == named for other in folder_owners(conn, but=ref)):
        return True
    return gone == [True] and not _left_on_disk(client, row["release_title"], mapper)


def _left_on_disk(client: DownloadClient | None, name: str, mapper: PathMapper) -> bool:
    """Whether a folder of this release is still in one of the client's category folders, or
    that cannot be told. A job the client lists no more takes no folder with it."""
    if client is None or any(c in name for c in "/\\\0") or name in ("", ".", ".."):
        return True
    try:
        return any(
            os.path.isdir(mapper.map(f"{category.dest_dir.rstrip('/')}/{name}"))
            for category in client.categories()
            if category.dest_dir.strip()
        )
    except (DownloadClientError, ValueError):
        return True


def retry(
    conn: sqlite3.Connection,
    mode: EngineMode,
    ref: str,
    *,
    now: datetime,
    client: DownloadClient | None,
    mapper: PathMapper,
    next_release: NextRelease | None,
    later: Callable[[Removal], None] | None = None,
    disk_missing: Callable[[str], str | None] = lambda _ref: None,
) -> str | None:
    """Stop this download, blocklist its release with its twins and fetch the next one for each
    season or movie it was for, unless *next_release* is None. Nothing is counted as a failure.
    Returns the new download's ref, None when nothing was taken (the unit is searched for
    then).

    One held because a disk is away is left as it is unless it is only to go, since nothing is
    wrong with its release: *disk_missing* says what it still lacks (Watcher.disk_missing). While
    that is a disk this raises ``EngineUnavailable`` with words for a person; once nothing is, the
    download goes on and its own ref is returned."""
    _require_on(mode)
    row = _download(conn, ref)
    if next_release and waits_for_disk(row["state"], row["last_error"]):
        missing = disk_missing(ref)
        if missing is None:
            missing = str(row["last_error"])
        if not missing:
            return ref
        if waits_for_disk("held", missing):
            words = plain_reason(missing)
            away = disk_is_away("held", missing)
            asks = asking.titles(conn).get((row["kind"], row["title_id"])) if away else None
            if asks:
                words = asking.words(asks)
            elif missing.endswith(CANNOT_MARK):
                words += ". It’s added by itself once it can"
            elif missing not in (DISK_AWAY, FINISH_AWAY):
                words += ". It’s added by itself once the disk is back"
            raise EngineUnavailable(words)
    stamp = now.isoformat()
    # Read before the grab ends: the twins come from the searches kept for the title.
    entries = failures._blocklist_entries(conn, row)
    # Why it was held says whether what was posted is bad; otherwise only that it was refused.
    held_as = row["last_error"] if row["state"] == "held" else None
    # Not TRIED_ANOTHER where nothing follows: that says a person waits for another copy.
    said = state.TRIED_ANOTHER if next_release else STOPPED
    reason = held_as if held_as in failures.PROVED_BAD else said
    # What a drop with no next brings of what is missing may be the only copy of it.
    if not next_release and held_as not in failures.PROVED_BAD and _brings_missing(conn, row["id"]):
        entries = []
    # Blocklisted first, so a stop from here on cannot leave the release free to be taken again.
    added = []
    for entry in entries:
        guid = entry.get("guid")
        if guid is not None and state.is_blocklisted(
            conn,
            row["kind"],
            str(entry["release_title"]),
            guid=str(guid),
            title_id=row["title_id"],
        ):
            continue
        added.append(
            state.add_blocklist(
                conn,
                row["kind"],
                row["title_id"],
                str(entry["release_title"]),
                stamp,
                guid=None if guid is None else str(guid),
                indexer_id=entry.get("indexer_id"),  # type: ignore[arg-type]
                published_at=entry.get("published_at"),  # type: ignore[arg-type]
                size_bytes=entry.get("size_bytes"),  # type: ignore[arg-type]
                reason=reason,
            )
        )
    left = _stop_grabs(
        conn,
        [row["id"]],
        stamp,
        said,
        client=client,
        mapper=mapper,
        later=later,
    )
    if left:
        # An import took it meanwhile: what it holds is wanted after all.
        state.remove_blocklist(conn, row["kind"], row["title_id"], added)
        raise AlreadyImporting(f"{ref} is being imported")
    if next_release is None:
        wanted.stop_upgrades(conn, row["id"])
        return None
    replacing: frozenset[int] = frozenset()
    if row["origin"] == "upgrade":
        # A download that also brought something missing was no swap of the rest.
        replacing = state.asked_of(conn, row["id"])
    fetched: str | None = None
    for kind, title_id, season in state.grab_units(conn, row["id"]):
        unit = Unit(kind, title_id, None if kind == "movie" else season)  # type: ignore[arg-type]
        try:
            next_release(unit, replacing)
        except Exception:
            logger.exception("fetching the next release after a retry failed")
            _search_again(conn, unit, stamp)
        fetched = fetched or _active_ref(conn, unit)
    return fetched


def _brings_missing(conn: sqlite3.Connection, grab_id: int) -> bool:
    """Whether the download is for anything that has no file of its own."""
    return (
        conn.execute(
            "SELECT 1 FROM engine_grab_items i"
            " LEFT JOIN engine_episodes e ON e.id = i.episode_id"
            " LEFT JOIN engine_movies m ON m.id = i.movie_id"
            " WHERE i.grab_id = ? AND (COALESCE(e.file_id, m.file_id) IS NULL"
            f" OR e.file_id IN ({NOT_THERE_SQL})"
            f" OR m.file_id IN ({FILMS_NOT_THERE_SQL})) LIMIT 1",
            (grab_id,),
        ).fetchone()
        is not None
    )


def _search_again(conn: sqlite3.Connection, unit: Unit, now: str) -> None:
    from mediaman.domain.engine.decide import search_state

    try:
        search_state.enqueue(conn, unit, "retry", now)
    except Exception:
        # The planner searches the unit again on its own.
        logger.exception("queueing a retry search failed")


def _active_ref(conn: sqlite3.Connection, unit: Unit) -> str | None:
    """The ref of the newest download holding the unit, None when none does."""
    params: tuple[int, ...]
    if unit.kind == "movie":
        sql, params = (
            "SELECT g.tracking_id FROM engine_grabs g JOIN engine_grab_items i ON i.grab_id = g.id"
            " WHERE i.active = 1 AND i.movie_id = ? ORDER BY g.id DESC LIMIT 1",
            (unit.title_id,),
        )
    else:
        sql, params = (
            "SELECT g.tracking_id FROM engine_grabs g JOIN engine_grab_items i ON i.grab_id = g.id"
            " JOIN engine_episodes e ON e.id = i.episode_id"
            " WHERE i.active = 1 AND e.series_id = ? AND e.season_number = ?"
            " ORDER BY g.id DESC LIMIT 1",
            (unit.title_id, unit.season or 0),
        )
    row = conn.execute(sql, params).fetchone()
    return None if row is None else str(row[0])


# === Wanting ===


def set_wanted(
    conn: sqlite3.Connection,
    mode: EngineMode,
    key: TitleKey,
    wanted_now: bool,
    seasons: frozenset[int] | None = None,
    *,
    now: datetime,
    press: Press,
    client: DownloadClient | None,
    mapper: PathMapper,
    search: bool = True,
) -> None:
    """Want it again (clearing an eviction, forgetting failed searches, and searching at once
    unless *search* is False) or stop wanting it and cancel its downloads not yet importing."""
    _require_on(mode)
    row = _tracked(conn, key)
    stamp = now.isoformat()
    if wanted_now:
        scope = _scope(conn, key, row, seasons, specials=False)
        if key.kind == "movie":
            wanted.redownload(conn, "movie", row["id"], now=stamp)
        else:
            wanted.redownload_series(conn, row["id"], seasons, stamp)
        state.unblock_reason(conn, key.kind, row["id"], STOPPED)
        if search:
            _press(press, _units(key, row, scope))
        return
    _scope(conn, key, row, seasons, specials=True)
    grabs = wanted.unmonitor(
        conn, _STORE_KIND[key.kind], row["id"], None if key.kind == "movie" else seasons, stamp
    )
    _stop_grabs(conn, grabs, stamp, UNWANTED, client=client, mapper=mapper)


def unfollow(conn: sqlite3.Connection, mode: EngineMode, key: TitleKey) -> None:
    """Stop wanting the seasons the source adds later to a show."""
    _require_on(mode)
    wanted.unfollow(conn, _tracked(conn, key)["id"])


def set_episodes_wanted(
    conn: sqlite3.Connection,
    mode: EngineMode,
    key: TitleKey,
    episodes: frozenset[EpisodeRef],
    wanted_now: bool,
    *,
    now: datetime,
    press: Press,
    client: DownloadClient | None,
    mapper: PathMapper,
    search: bool = True,
    copies: bool = True,
    for_season: bool = False,
) -> None:
    """Want these episodes alone of their seasons and search at once unless *search* is False
    (*copies* and *for_season* as ``wanted.set_episodes_wanted`` takes them), or stop wanting them and cancel each download every episode of which is now unwanted."""
    _require_on(mode)
    if key.kind == "movie":
        raise ValueError("a movie has no episodes")
    row = _tracked(conn, key)
    if not episodes:
        return
    try:
        grabs = wanted.set_episodes_wanted(
            conn,
            row["id"],
            [(e.season, e.number) for e in episodes],
            wanted_now,
            copies=copies,
            for_season=for_season,
        )
    except wanted.SeasonEvicted as exc:
        raise Evicted(str(exc)) from None
    if wanted_now:
        state.unblock_reason(conn, key.kind, row["id"], STOPPED)
        if search:
            _press(press, _units(key, row, {e.season for e in episodes}))
        return
    stamp = now.isoformat()
    _stop_grabs(conn, grabs, stamp, UNWANTED, client=client, mapper=mapper)


def add_title(
    conn: sqlite3.Connection,
    mode: EngineMode,
    key: TitleKey,
    seasons: frozenset[int] | None = None,
    *,
    follow: bool = False,
    now: datetime,
    sources: RefreshSources,
    refresh_title: RefreshTitle,
    press: Press,
) -> Added:
    """Track a title, want it (what is evicted stays unwanted) and search for it at once."""
    _require_on(mode)
    if key.kind == "movie" and seasons is not None:
        raise ValueError("a movie has no seasons")
    row = _find(conn, key)
    created = row is None
    if row is None:
        row, created = _create(conn, key, seasons, now, sources, refresh_title)
    scope = _scope(conn, key, row, seasons, specials=seasons is not None)
    outcome = AddOutcome.ADDED if created else _outcome(conn, key, row, scope)
    followed = not created and _is_followed(conn, key)
    if key.kind == "movie":
        wanted.want(conn, "movie", row["id"])
    else:
        wanted.want(conn, "series", row["id"], scope, follow=seasons is None)
        if follow:
            wanted.follow_later(conn, row["id"])
    if outcome is not AddOutcome.ALREADY_TRACKED:
        state.unblock_reason(conn, key.kind, row["id"], STOPPED)
    title = reads.title_for(conn, key.kind, tmdb_id=key.tmdb_id)
    assert title is not None  # it was found or created above
    _press(press, _units(key, row, _unevicted(conn, key, row, scope)))
    return Added(title, outcome, _is_followed(conn, key) and not followed)


def add_beside(
    conn: sqlite3.Connection,
    mode: EngineMode,
    tmdb_id: int,
    series_id: int,
    *,
    now: datetime,
    sources: RefreshSources,
    refresh_title: RefreshTitle,
) -> None:
    """Track a show in the library and folder of the show *series_id*, with nothing of it wanted."""
    _require_on(mode)
    key = TitleKey("tv", tmdb_id)
    beside = conn.execute("SELECT * FROM engine_series WHERE id = ?", (series_id,)).fetchone()
    if beside is not None and _find(conn, key) is None:
        _create(conn, key, frozenset(), now, sources, refresh_title, beside=beside)


def _is_followed(conn: sqlite3.Connection, key: TitleKey) -> bool:
    """Whether the seasons the source adds later to a show are wanted."""
    if key.kind == "movie":
        return False
    row = conn.execute(
        "SELECT monitor_new FROM engine_series WHERE tmdb_id = ?", (key.tmdb_id,)
    ).fetchone()
    return row is not None and row["monitor_new"] != "none"


def _outcome(
    conn: sqlite3.Connection, key: TitleKey, row: sqlite3.Row, scope: frozenset[int]
) -> AddOutcome:
    if key.kind == "movie":
        evicted, unwanted = row["evicted_at"] is not None, not row["monitored"]
    else:
        marks = ", ".join("?" for _ in scope)
        found = conn.execute(
            f"SELECT monitored, evicted_at FROM engine_seasons WHERE series_id = ?"
            f" AND season_number IN ({marks})",
            (row["id"], *scope),
        ).fetchall()
        evicted = any(r["evicted_at"] is not None for r in found)
        unwanted = any(not r["monitored"] for r in found)
    if evicted:
        return AddOutcome.EVICTED
    return AddOutcome.WANTED_AGAIN if unwanted else AddOutcome.ALREADY_TRACKED


def _unevicted(
    conn: sqlite3.Connection, key: TitleKey, row: sqlite3.Row, scope: frozenset[int]
) -> frozenset[int]:
    if key.kind == "movie":
        return frozenset() if row["evicted_at"] is not None else scope
    marks = ", ".join("?" for _ in scope)
    rows = conn.execute(
        f"SELECT season_number FROM engine_seasons WHERE series_id = ? AND evicted_at IS NULL"
        f" AND season_number IN ({marks})",
        (row["id"], *scope),
    )
    return frozenset(r[0] for r in rows)


def _create(
    conn: sqlite3.Connection,
    key: TitleKey,
    seasons: frozenset[int] | None,
    now: datetime,
    sources: RefreshSources,
    refresh_title: RefreshTitle,
    beside: sqlite3.Row | None = None,
) -> tuple[sqlite3.Row, bool]:
    """Look the title up, track it and read its episodes; the flag says this call added it
    (not another call meanwhile). It goes to the library and folder of the title *beside*, where
    that is given. Nothing is left behind when it fails."""
    if sources.tmdb is None:
        raise EngineUnavailable("no TMDB key is set, so a title cannot be looked up")
    try:
        info = (
            sources.tmdb.movie(key.tmdb_id)
            if key.kind == "movie"
            else sources.tmdb.series(key.tmdb_id)
        )
    except TmdbNotFoundError:
        raise UnknownTitle(f"TMDB has no {key}") from None
    except TmdbError as exc:
        raise EngineUnavailable(f"TMDB did not answer: {exc}") from exc
    library: Mapping[str, Any] | sqlite3.Row | None = beside
    settings: Mapping[str, Any] | None
    if beside is not None:
        settings = config_store.get_library_settings(conn, beside["plex_library_id"] or "")
    else:
        # An anime with no anime library to go to lies with TV, and is searched for as one.
        kind_of = "anime" if isinstance(info, SeriesInfo) and info.anime else key.kind
        wants = config_store.download_kind(conn, kind_of)
        library = settings = next(
            (
                lib
                for lib in config_store.list_library_settings(conn)
                if lib["kind"] == wants and lib["root_folder_id"] is not None
            ),
            None,
        )
    if library is None:
        raise EngineUnavailable(f"no {wants} library with a root folder is set up")
    stamp = now.isoformat()
    where = {
        "plex_library_id": library["plex_library_id"],
        "root_folder_id": library["root_folder_id"],
        "year": info.year,
        "imdb_id": info.imdb_id,
        "original_language": info.original_language,
    }
    tvdb_id = None if key.kind == "movie" else info.tvdb_id  # type: ignore[union-attr]
    try:
        # One transaction, so two titles of one name added at once cannot take one folder.
        with write_transaction(conn):
            where["path"] = store.free_folder(
                conn,
                _STORE_KIND[key.kind],
                library["root_folder_id"],
                naming.title_folder(info.title, info.year, key.tmdb_id),
                year=info.year,
                tmdb_id=key.tmdb_id,
                tvdb_id=tvdb_id,
            )
            if isinstance(info, MovieInfo):
                title_id = store.add_movie(
                    conn, tmdb_id=key.tmdb_id, title=info.title, now=stamp, **where
                )
            else:
                title_id = store.add_series(
                    conn,
                    tmdb_id=key.tmdb_id,
                    title=info.title,
                    now=stamp,
                    series_type=series_type_of(info, settings),
                    # A whole show is wanted as it is read, so a restart meanwhile loses nothing;
                    # one asked for by season, only once its seasons are chosen.
                    monitor_new="all" if seasons is None else "none",
                    tvdb_id=tvdb_id,
                    **where,
                )
    except sqlite3.IntegrityError:
        row = _find(conn, key)
        if row is None:
            raise
        return row, False
    kind = _STORE_KIND[key.kind]
    try:
        if refresh_title(conn, key.kind, title_id, now, sources) is None:
            raise EngineUnavailable("the title's details could not be read, try again")
        have = _seasons_of(conn, title_id)
        if seasons is not None and (missing := seasons - have):
            raise ValueError(f"no season {sorted(missing)} of {key}")
    except BaseException:
        store.delete_title(conn, kind, title_id)
        raise
    row = _find(conn, key)
    assert row is not None  # added above
    return row, True


# === Files and overrides ===


def forget_files(
    conn: sqlite3.Connection,
    mode: EngineMode,
    key: TitleKey,
    season: int | None = None,
    gone: Collection[str] | None = None,
    *,
    now: datetime,
    client: DownloadClient | None,
    mapper: PathMapper,
) -> tuple[MediaFile, ...]:
    """Evict the movie, or the season (the whole show when *season* is None): record it,
    cancel its downloads not yet importing and forget its files, which come back, or only those
    at the paths *gone*. A file still in use, by an episode left wanted or by an import, is kept
    and not returned."""
    _require_on(mode)
    row = _tracked(conn, key)
    files = reads.files_by_id(conn, key, season)
    unlink: list[int] | None = None
    if gone is not None:
        files = {i: f for i, f in files.items() if f.path in gone}
        # The season's own link to a file that another season holds goes too: that one keeps it.
        elsewhere = {} if season is None else reads.files_by_id(conn, key)
        unlink = [
            *files,
            *(i for i, f in elsewhere.items() if any(e.season != season for e in f.episodes)),
        ]
    stamp = now.isoformat()
    if key.kind == "movie":
        grabs = wanted.mark_evicted(conn, "movie", row["id"], None, stamp, files=unlink)
    elif season is None:
        grabs = wanted.evict_series(conn, row["id"], stamp, files=unlink)
    else:
        grabs = wanted.mark_evicted(conn, "series", row["id"], season, stamp, files=unlink)
    forgotten = []
    for file_id, file in files.items():
        try:
            store.remove_file(conn, "movie" if key.kind == "movie" else "episode", file_id)
        except ValueError:
            # Another episode still holds it, or an import in flight names it as the one it
            # replaces: it is not the caller's to delete.
            logger.info("the file %s is kept: it is still in use", file_id)
            continue
        forgotten.append(file)
    _stop_grabs(conn, grabs, stamp, "the title was evicted", client=client, mapper=mapper)
    return tuple(sorted(forgotten, key=lambda f: f.path))


def set_overrides(
    conn: sqlite3.Connection, mode: EngineMode, key: TitleKey, overrides: Overrides
) -> None:
    """Replace the title's overrides: its own profile, and the changes laid over the profile."""
    _require_on(mode)
    row = _tracked(conn, key)
    changes: dict[str, object] = {}
    if overrides.refused_terms:
        changes["refused_terms"] = list(overrides.refused_terms)
    if overrides.dolby_vision_allowed is not None:
        changes["dolby_vision_allowed"] = overrides.dolby_vision_allowed
    store.set_title_profile(
        conn,
        _STORE_KIND[key.kind],
        row["id"],
        overrides.quality_profile_id,
        json.dumps(changes) if changes else None,
    )


def unblock(
    conn: sqlite3.Connection,
    mode: EngineMode,
    key: TitleKey,
    ids: frozenset[int] | None,
    *,
    now: datetime,
) -> int:
    """Remove these blocklist entries of the title (None: all); how many went."""
    _require_on(mode)
    row = _tracked(conn, key)
    return state.remove_blocklist(conn, key.kind, row["id"], ids, now=now.isoformat())


# === Switching on ===


def rekey_at_switch_on(
    conn: sqlite3.Connection,
    *,
    now: datetime,
    client: DownloadClient | None,
    mapper: PathMapper,
    secret_key: str,
) -> None:
    """Carry the rows mediaman keyed by Sonarr and Radarr ids over to the engine's ids
    (``migrate.rekey``; a run after one that finished changes nothing), and cancel the
    downloads of the titles a booked deletion evicted. A refusal is logged and the next start
    tries again; until then ``health`` names it."""
    from mediaman.domain.engine.migrate import rekey

    try:
        done = rekey.rekey(conn, now=now.isoformat())
    except rekey.RekeyRefused as exc:
        logger.error(
            "the rows kept by Sonarr and Radarr ids were not moved to the engine (%s);"
            " the next start tries again",
            exc,
        )
        return
    except Exception:
        # The engine runs on without it; the next start tries again.
        logger.exception("moving the rows kept by Sonarr and Radarr ids to the engine failed")
        return
    if not done.already_done:
        logger.warning(
            "moved the rows kept by Sonarr and Radarr ids to the engine: %s; %d titles"
            " evicted for deletions the arrs were never told of; %d ids not found. To roll"
            " back to the arrs, set MEDIAMAN_ENGINE to off, restart and run"
            " mediaman-migrate-arr --undo-rekey --apply",
            ", ".join(f"{n} {table}" for table, n in done.rows.items()) or "no rows",
            done.evicted,
            len(done.unmatched),
        )
    if done.put_back:
        from mediaman.domain.media_actions import swap as swaps

        swaps.scan_folders(conn, secret_key, done.put_back)
    if done.grabs:
        _stop_grabs(
            conn, done.grabs, now.isoformat(), "the title was evicted", client=client, mapper=mapper
        )
