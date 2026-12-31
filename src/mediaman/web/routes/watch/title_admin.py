"""What only an admin is told of one title on its page: its size, dates, keeps and cleanup, what
the download engine holds of it, and what a download of it would take.

For every title: one in the library, one evicted, and one only asked for or yet to be.
"""

from __future__ import annotations

import logging
import re
import sqlite3
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from mediaman.domain.auth.middleware import get_current_admin
from mediaman.domain.engine import current
from mediaman.domain.engine.api import (
    Engine,
    EngineError,
    EngineUnavailable,
    Title,
    UnknownTitle,
)
from mediaman.domain.engine.gate import engine_mode
from mediaman.domain.eviction.config import EvictionConfig, read_eviction_config
from mediaman.domain.eviction.copies import is_fresh
from mediaman.domain.eviction.disks import disk_of_path, library_disks
from mediaman.domain.eviction.line import ARRIVED_TODAY_FOR, GB, left_today, reclaimable_by_disk
from mediaman.domain.eviction.playing import playing_now
from mediaman.domain.library import catalog
from mediaman.domain.library.following import show_title
from mediaman.domain.library.scanner.repository.scheduled_actions import (
    fetch_ids_without_own_files,
)
from mediaman.platform.db import get_db
from mediaman.shared.format import format_bytes
from mediaman.shared.time import now_utc, parse_iso_utc
from mediaman.web.repository import watch_library as lib
from mediaman.web.repository.kept import (
    SeasonRow,
    fetch_keep,
    fetch_seasons_for_show,
    fetch_show_kept_status,
)
from mediaman.web.repository.library_query import protection_label
from mediaman.web.repository.watch_progress import later, set_aside_last_watches
from mediaman.web.responses import not_found, respond_err, respond_ok
from mediaman.web.routes.kept import _keep_reply
from mediaman.web.routes.watch.catalog_api import REF_RE
from mediaman.web.routes.watch.pages import held_show_tmdb_id

logger = logging.getLogger(__name__)

router = APIRouter()

_SEASONS_RE = re.compile(r"[0-9]{1,4}(,[0-9]{1,4}){0,499}")
_MB = 1024 * 1024


def _keep(facts: lib.TitleFacts) -> dict[str, str]:
    if facts.show_keep is not None:
        return {"state": "show_kept", "label": protection_label(*facts.show_keep) or "Kept"}
    keeps = list(facts.item_keeps.values())
    total = len(facts.item_ids)
    if keeps and len(keeps) == total:
        if all(action == "protected_forever" for action, _ in keeps):
            return {"state": "forever", "label": "Kept forever"}
        soonest = min((k for k in keeps if k[0] != "protected_forever"), key=lambda k: k[1] or "")
        return {"state": "kept", "label": protection_label(*soonest) or "Kept"}
    if keeps:
        return {"state": "none", "label": f"{len(keeps)} of {total} seasons kept"}
    return {"state": "none", "label": "Not kept"}


# Why the evictor leaves a title alone, by its copy check's reason.
_NO_COPY: dict[str | None, str] = {
    None: "no copy to download again",
    "hand_picked": "its copy was picked by hand",
    "error": "its copy could not be checked",
}


def _cleanup(
    conn: sqlite3.Connection, kind: str, key: str, facts: lib.TitleFacts, kept: bool, now: datetime
) -> dict[str, str | None]:
    """What eviction does with a library title: never with a keep; not at all while eviction or
    downloads are off, the library is not brought in or another title uses its files; not
    while it is new, nor while only what can be downloaded again is evicted and its copy check
    found none; else only when its disk needs the room."""
    if kept:
        return {"label": "Never evicted", "sub": None}
    if why := _never_evictable(conn, kind, facts):
        return {"label": "Not evicted", "sub": why}
    # A show's earlier seasons stay while its latest one does.
    latest = conn.execute(
        "SELECT added_at FROM media_items WHERE id = ?",
        (lib.last_evicted_of(conn, facts.item_ids),),
    ).fetchone()
    added = parse_iso_utc(latest["added_at"]) if latest else None
    if added is not None and now - added < ARRIVED_TODAY_FOR:
        tmdb_id = lib.film_tmdb_id(conn, key) if kind == "movie" else None
        again = tmdb_id is not None and lib.was_evicted_film(conn, tmdb_id)
        return {
            "label": "Stays at least a day",
            "sub": "downloaded again today" if again else "arrived today",
        }
    check = lib.last_copy_check(conn, facts.item_ids)
    checked = parse_iso_utc(check["checked_at"]) if check else None
    if (
        check is not None
        and not check["found"]
        and checked is not None
        and is_fresh(checked, now)
        and read_eviction_config(conn).evict_only_recoverable
    ):
        return {"label": "Not evicted", "sub": _NO_COPY.get(check["reason"], _NO_COPY[None])}
    return {"label": "Reclaimable", "sub": "only if its disk needs room"}


def _never_evictable(conn: sqlite3.Connection, kind: str, facts: lib.TitleFacts) -> str | None:
    """Why eviction could not take the title whatever room its disk needs; None when it could."""
    if read_eviction_config(conn).mode == "off":
        return "eviction is off"
    if engine_mode() != "on":
        return "downloads are switched off"
    # A show's earlier seasons stay while its latest one does.
    latest = lib.last_evicted_of(conn, facts.item_ids)
    if latest in fetch_ids_without_own_files(conn):
        return f"another title uses its file{'' if kind == 'movie' else 's'}"
    return None


def _last_watched(
    conn: sqlite3.Connection,
    film_key: str,
    plex_last: str | None = None,
    tmdb_id: int | None = None,
) -> str | None:
    """When the film was last watched. *plex_last* is the library's own record, which covers
    watching in a Plex app. *tmdb_id* is of a film in the library, whose place set aside while it
    was away counts until the scan gives it back."""
    last = lib.last_watch_of(conn, film_key)
    aside = set_aside_last_watches(conn, tmdb_id).get(tmdb_id) if tmdb_id else None
    return later(later(last[0] if last else None, aside[0] if aside else None), plex_last)


def _evicted_facts(conn: sqlite3.Connection, e: lib.Evicted) -> dict[str, Any]:
    """An evicted film's facts, from its eviction: no scan holds it now."""
    return {
        "size": format_bytes(e.size_bytes) if e.size_bytes else None,
        "size_bytes": e.size_bytes,
        "added": lib.item_added_at(conn, e.media_key),
        "last_watched": _last_watched(conn, e.media_key),
        "deletion": None,
        "deletions": [],
        "keep": None,
        "cleanup": None,
        "evicted": {"at": e.evicted_at},
        "actions": {"keep_wrapper": None, "delete": None},
    }


def _evicted_film(
    conn: sqlite3.Connection, libraries: list[str], tmdb_id: int | None, key: str | None = None
) -> lib.Evicted | None:
    """The film *tmdb_id*'s eviction where it is not back; given *key*, only one of that
    library key."""
    if tmdb_id is None:
        return None
    return next(
        (
            e
            for e in lib.evicted_titles(conn, libraries, tmdb_ids=[tmdb_id])
            if e.season_number is None
            and e.tmdb_id == tmdb_id
            and (key is None or e.media_key == key)
        ),
        None,
    )


def facts_of(conn: sqlite3.Connection, libraries: list[str], ref: str) -> dict[str, Any] | None:
    """The facts of the library or evicted title *ref* as an admin is shown them; None for
    a title that has none."""
    if ref.startswith("tmdb-movie-"):
        gone = _evicted_film(conn, libraries, int(ref.removeprefix("tmdb-movie-")))
        return _evicted_facts(conn, gone) if gone else None
    if not ref.startswith(("movie-", "show-")):
        return None
    kind, _, key = ref.partition("-")
    if kind == "movie" and (
        gone := _evicted_film(conn, libraries, lib.film_tmdb_id(conn, key), key)
    ):
        return _evicted_facts(conn, gone)
    now = now_utc()
    # Read before what the page shows, so a keep made between the two is never taken for the one shown.
    read = fetch_keep(conn, key) if kind == "movie" else None
    facts = lib.title_facts(conn, libraries, kind, key, now)
    if facts is None:
        return None
    keep = _keep(facts)
    is_show = kind == "show"
    delete: dict[str, Any]
    if is_show:
        delete = {"kind": "seasons", "show_rk": key, "title": facts.title}
    else:
        delete = {"kind": "movie", "id": key, "title": facts.title}
    return {
        "size": format_bytes(facts.size_bytes),
        "size_bytes": facts.size_bytes,
        "added": facts.added_at,
        "last_watched": _last_watched(conn, key, facts.last_watched_at, lib.film_tmdb_id(conn, key))
        if kind == "movie"
        else facts.last_watched_at,
        # Nothing is deleted on a date any more.
        "deletion": None,
        "deletions": [],
        "keep": keep,
        "show_keep": _keep_reply(fetch_show_kept_status(conn, key), now) if is_show else None,
        "cleanup": _cleanup(conn, kind, key, facts, keep["state"] != "none", now),
        "evicted": None,
        "actions": {
            "keep_wrapper": {
                "id": facts.item_ids[0],
                "is_tv": is_show,
                "show_rk": key if is_show else "",
                "has_rk": is_show,
                "show_title": facts.title,
                "keep": read.as_read() if read else None,
                "seasons": len(facts.item_ids) if is_show else None,
                "has_keeps": facts.show_keep is not None or bool(facts.item_keeps),
            },
            "delete": delete,
        },
    }


#: The facts of a title no scan has seen.
_NO_FACTS: dict[str, Any] = {
    "size": None,
    "size_bytes": None,
    "added": None,
    "last_watched": None,
    "deletion": None,
    "deletions": [],
    "keep": None,
    "cleanup": None,
    "evicted": None,
    "actions": {},
}


def tracked_title(conn: sqlite3.Connection, engine: Engine, ref: str) -> Title | None:
    """The tracked title the page's *ref* is: a library film or show by its ids and folder,
    or a catalog title by its TMDB id."""
    if not REF_RE.fullmatch(ref):
        return None
    kind, _, rest = ref.partition("-")
    if kind == "tmdb":
        which, _, tmdb = rest.partition("-")
        return engine.title_for("movie" if which == "movie" else "tv", tmdb_id=int(tmdb))
    if kind == "show":
        return show_title(conn, engine, rest)
    if kind != "movie":
        return None
    row = conn.execute(
        "SELECT tmdb_id, file_path FROM media_items WHERE id = ? AND media_type = 'movie'",
        (rest,),
    ).fetchone()
    if row is None:
        return None
    return engine.title_for("movie", tmdb_id=row["tmdb_id"], path=row["file_path"] or None)


def _is_film(ref: str) -> bool:
    return ref.startswith(("movie-", "tmdb-movie-"))


def _library_settings(
    conn: sqlite3.Connection, ref: str, title: Title | None
) -> dict[str, Any] | None:
    """The settings of the library the title is in, or that a request for it goes to: None
    where there is none, or where only TMDB could say whether a show goes with the anime."""
    # Imported here, so that a start with downloads off loads no engine.
    from mediaman.domain.engine import config_store

    settings = config_store.list_library_settings(conn)
    library = title.library_id if title else None
    if library is None and not ref.startswith("tmdb-"):
        row = conn.execute(
            "SELECT plex_library_id FROM media_items WHERE id = ? OR show_rating_key = ? LIMIT 1",
            2 * (ref.partition("-")[2],),
        ).fetchone()
        library = str(row[0]) if row else None
    if library is not None:
        return next((s for s in settings if s["plex_library_id"] == library), None)
    first = {s["kind"]: s for s in reversed(settings) if s["root_folder_id"] is not None}
    if _is_film(ref):
        return first.get("movie")
    if title is not None:
        return first.get("anime" if title.anime else "tv")
    if "anime" in first:
        held = catalog.held_details("tv", int(ref.rpartition("-")[2])) or {}
        if {"Animation", "Anime"} & set(held.get("genres", ())):
            return None
    return first.get("tv")


def _rules_of(
    conn: sqlite3.Connection, ref: str, title: Title | None, settings: dict[str, Any] | None
) -> list[dict[str, Any]]:
    """What bounds the quality of the title: its own rules, else its library's; none where
    neither has any, and both that it may get for a show that may go with the anime, which only
    its asking settles."""
    # Imported here, so that a start with downloads off loads no engine.
    from mediaman.domain.engine import config_store

    rules = {p["id"]: p for p in config_store.list_profiles(conn)}
    ids = [
        (title.overrides.quality_profile_id if title else None)
        or (settings["profile_id"] if settings else None)
    ]
    if title is None and settings is None and ref.startswith("tmdb-tv-"):
        of = {
            s["kind"]: s["profile_id"]
            for s in reversed(config_store.list_library_settings(conn))
            if s["root_folder_id"] is not None
        }
        ids = [of.get("tv"), of.get("anime")]
    fields = ("min_quality", "cutoff_quality", "max_quality", "upgrades_allowed")
    return [{k: rules[i][k] for k in fields} for i in dict.fromkeys(ids) if i in rules]


def _own_quality(
    conn: sqlite3.Connection, title: Title | None, settings: dict[str, Any] | None
) -> bool:
    """Whether the title's quality is its own, as Settings lists them: rules other than its
    library's, or something laid over those that they do not say themselves."""
    # Imported here, so that a start with downloads off loads no engine.
    from mediaman.domain.engine import config_store

    if title is None:
        return False
    own, followed = title.overrides, settings["profile_id"] if settings else None
    if own.quality_profile_id not in (None, followed):
        return True
    rules = config_store.get_profile(conn, followed) if followed else None
    if rules is None:
        return False
    laid = own.dolby_vision_allowed
    return (laid is not None and laid != rules["dolby_vision_allowed"]) or (
        bool(own.refused_terms) and list(own.refused_terms) != rules["refused_terms"]
    )


def _engine_block(
    conn: sqlite3.Connection,
    engine: Engine,
    title: Title | None,
    ref: str,
    held: list[SeasonRow],
    now: datetime,
    admin: str,
) -> dict[str, Any]:
    """What the engine holds of the title, with every season of it the library has, those the
    engine does not track too.

    A show's ``stays`` are the seasons that would be followed on once every season held here is
    deleted by *admin*, and ``here`` those of them that are in already; both absent where the
    engine cannot say."""
    # Imported here, so that a start with downloads off loads no engine.
    from mediaman.domain.media_actions.deletion import fetches_more, here_already, still_to_come

    settings = _library_settings(conn, ref, title)
    kind = "movie" if _is_film(ref) else "tv"
    state = engine.states([title.key]).get(title.key) if title else None
    tracked = {s.number: s for s in state.seasons} if state else {}
    wanted = {number: s.wanted for number, s in tracked.items()}
    seasons: list[dict[str, Any]] = [
        {
            "number": s.season_number,
            "wanted": wanted.get(s.season_number, False),
            "id": s.id,
            "bytes": s.file_size_bytes,
            "keep": _keep_reply(s.keep, now),
        }
        for s in held
        if s.season_number is not None
    ]
    here = {s["number"] for s in seasons}
    seasons += [
        {"number": number, "wanted": is_wanted, "id": None, "bytes": None, "keep": None}
        for number, is_wanted in wanted.items()
        if number not in here
    ]
    for season in seasons:
        of = tracked.get(season["number"])
        season["more"] = of is not None and fetches_more(of)
    block = {
        "quality": _rules_of(conn, ref, title, settings),
        "own_quality": _own_quality(conn, title, settings),
        # The place of Settings where its quality is set: only a title the engine tracks has one.
        "quality_page": f"settings/libraries/title-{kind}-{title.key.tmdb_id}" if title else None,
        "files": len(engine.files_of(title.key)) if title else 0,
        "seasons": sorted(seasons, key=lambda s: s["number"]),
    }
    if kind == "tv":
        gone: set[int | None] = {s.season_number for s in held}
        try:
            stays = still_to_come(conn, engine, title.key, gone, admin) if title else []
            block.update(stays=stays, here=here_already(engine, title.key, stays) if title else [])
        except (EngineError, sqlite3.Error):
            logger.warning("watch.admin_title_stays_unread ref=%s", ref, exc_info=True)
    return block


def _running_engine() -> Engine | None:
    if engine_mode() != "on":
        return None
    try:
        return current.engine()
    except EngineUnavailable:
        return None


def _catch_up(conn: sqlite3.Connection, engine: Engine, title: Title, ref: str) -> None:
    """Give the library the size of the files that came since it last read the title from Plex:
    a copy that took the place of another is read only at the next sync, and a delete is asked
    about by this size."""
    try:
        files = engine.files_of(title.key)
        folders = tuple(folder.rstrip("/") + "/" for folder in title.folders)
        rows = conn.execute(
            "SELECT id, season_number, file_path, file_size_bytes, last_scanned_at"
            " FROM media_items WHERE id = ? OR show_rating_key = ?",
            2 * (ref.partition("-")[2],),
        ).fetchall()
        for row in rows:
            here = [
                f
                for f in files
                if title.key.kind == "movie"
                or any(e.season == row["season_number"] for e in f.episodes)
            ]
            read = parse_iso_utc(row["last_scanned_at"])
            size = sum(f.size_bytes for f in here)
            if (
                not here
                or read is None
                or max(f.imported_at for f in here) <= read
                or size == row["file_size_bytes"]
                # Another edition of the film, which the engine has no file of.
                or (row["season_number"] is None and not str(row["file_path"]).startswith(folders))
            ):
                continue
            with conn:
                conn.execute(
                    "UPDATE media_items SET file_size_bytes = ? WHERE id = ?", (size, row["id"])
                )
    except (EngineError, sqlite3.Error):
        logger.warning("watch.admin_title_size_unread ref=%s", ref, exc_info=True)


def card_of(conn: sqlite3.Connection, ref: str, admin: str) -> dict[str, Any] | None:
    """All that *admin* is told of the title *ref*; None for a library title that is not there, as
    is one in a library that is not scanned, and with downloads off for one not in the library."""
    now = now_utc()
    engine = _running_engine()
    title = tracked_title(conn, engine, ref) if engine else None
    if engine and title and not ref.startswith("tmdb-"):
        _catch_up(conn, engine, title, ref)
    facts = facts_of(conn, lib.scanned_library_ids(conn), ref)
    if facts is None and not (ref.startswith("tmdb-") and engine_mode() == "on"):
        return None
    out = dict(_NO_FACTS if facts is None else facts)
    held: list[SeasonRow] = []
    if facts is not None and (wrapper := facts["actions"]["keep_wrapper"]) and wrapper["show_rk"]:
        # Never those of another show, whose title alone is this key.
        own = conn.execute(
            "SELECT id FROM media_items WHERE show_rating_key = ?", (wrapper["show_rk"],)
        )
        ids = {row[0] for row in own}
        held = [s for s in fetch_seasons_for_show(conn, wrapper["show_rk"]) if s.id in ids]
    out["engine"] = None
    if engine is not None:
        try:
            out["engine"] = _engine_block(conn, engine, title, ref, held, now, admin)
        except UnknownTitle:
            # Taken out of the engine as it was read.
            out["engine"] = _engine_block(conn, engine, None, ref, held, now, admin)
    return out


@router.get("/api/watch/admin/title/{ref}")
def api_watch_admin_title(ref: str, admin: str = Depends(get_current_admin)) -> JSONResponse:
    """Size, dates, keeps and cleanup of a title, what its Keep and Delete controls act on, and
    its rules, files, refused copies and seasons; of a film evicted, its size then and when it
    was evicted."""
    if not REF_RE.fullmatch(ref):
        return not_found()
    card = card_of(get_db(), ref, admin)
    return not_found() if card is None else respond_ok(card)


def _minutes(
    conn: sqlite3.Connection, engine: Engine | None, title: Title | None, ref: str,
    seasons: set[int] | None, today: str,
) -> int | None:  # fmt: skip
    """The running time of what a request would fetch: the film, or the episodes of *seasons*
    (None: of all but the specials) that are out and not here. None when it is not known."""
    kind = "movie" if _is_film(ref) else "tv"
    tmdb_id = title.key.tmdb_id if title else None
    if tmdb_id is None and ref.startswith("tmdb-"):
        tmdb_id = int(ref.rpartition("-")[2])
    elif tmdb_id is None and kind == "movie":
        tmdb_id = lib.film_tmdb_id(conn, ref.partition("-")[2])
    elif tmdb_id is None:
        show = lib.find_show(conn, lib.scanned_library_ids(conn), ref.partition("-")[2])
        tmdb_id = held_show_tmdb_id(conn, show) if show else None
    held = catalog.held_details(kind, tmdb_id) if tmdb_id else None
    each = held["runtime_min"] if held else None
    if not held or not each or kind == "movie":
        return each

    def asked(number: int) -> bool:
        return number > 0 if seasons is None else number in seasons

    if engine is not None and title is not None:
        episodes = sum(
            asked(e.episode.season)
            and not e.has_file
            and e.air_date is not None
            and e.air_date.isoformat() <= today
            for e in engine.episodes(title.key)
        )
    else:
        episodes = sum(
            s["episode_count"] or 0
            for s in held["tmdb_seasons"]
            if asked(s["number"]) and s["air_date"] and s["air_date"] <= today
        )
    return each * episodes or None


def _size_range(profile: dict[str, Any], minutes: int) -> tuple[int, int] | None:
    """What *minutes* of the quality *profile* aims for usually take, within its own limits."""
    # Imported here, so that a start with downloads off loads no engine.
    from mediaman.domain.engine import quality_files

    aims_for = profile["cutoff_quality"].casefold()
    rate = next(
        (x["mb_min"] for x in quality_files.qualities(profile["kind"])
         if x["name"].casefold() == aims_for),
        None,
    )  # fmt: skip
    if rate is None:
        return None
    least, most = profile["min_mb_per_min"] or 0, profile["max_mb_per_min"] or float("inf")
    low, high = (int(min(max(mb, least), most) * minutes * _MB) for mb in rate)
    return low, high


def _folder_of(
    conn: sqlite3.Connection, title: Title | None, settings: dict[str, Any] | None
) -> str | None:
    """The library folder a download of the title goes to: the one it is in, else its library's."""
    # Imported here, so that a start with downloads off loads no engine.
    from mediaman.domain.engine.library.store import list_root_folders

    for root in list_root_folders(conn):
        if title and title.folder.startswith(root["path"].rstrip("/") + "/"):
            return str(root["path"])
        if not (title and title.folder) and settings and root["id"] == settings["root_folder_id"]:
            return str(root["path"])
    return None


def _evicts(conn: sqlite3.Connection, folder: str, lacks: int, cfg: EvictionConfig) -> bool:
    """Whether the evictor would remove titles to give the disk of *folder* what it *lacks*."""
    disks = library_disks(conn)
    disk = disk_of_path(folder, disks)
    if disk is None:
        return False
    # The others' lines tell whether a season may go together with its later ones there.
    disks = [disk, *(one for one in disks if one != disk)]
    now = now_utc()
    try:
        queue = current.engine().queue()
    except EngineError:
        return False
    # Plex is not asked: what plays there frees nothing now, and is one title among many.
    playing = playing_now(conn, tuple)
    figures = reclaimable_by_disk(conn, disks, playing=playing, queue=queue, cfg=cfg, now=now)[0]
    today = left_today(conn, disk.disk_key, cfg, now)
    return figures.reclaimable_bytes >= lacks and (today is None or today >= lacks)


def _room_for_new(
    conn: sqlite3.Connection, settings: dict[str, Any], keep: int, high: int | None
) -> tuple[int, bool] | None:
    """``_across_disks`` for a title the engine does not have, by its library's settings."""
    # Imported here, so that a start with downloads off loads no engine.
    from mediaman.domain.engine.decide.specs import MIN_FREE_AFTER_BYTES
    from mediaman.domain.engine.library import places, presence
    from mediaman.domain.engine.search import space
    from mediaman.domain.eviction import across

    kind = settings["kind"]
    ready = places.roots_for(conn, settings["plex_library_id"], kind)
    if len({root.disk_id or -root.id for root in ready}) < 2:
        return None
    away = set(presence.away(conn))
    there = [root for root in ready if root.path not in away]
    rooms = space.Rooms(conn)
    keep = max(keep - MIN_FREE_AFTER_BYTES, 0)
    free = {root.path: rooms.into(root.path, kind, keep) for root in there}
    spare = max(free.values(), default=0)
    if not high or any(space.has_room(room, high) for room in free.values()):
        return max(spare, 0), False
    by_disk = {root.disk_id: root for root in reversed(there) if root.disk_id}
    disks = [
        disk._replace(roots=(root,))
        for i, root in by_disk.items()
        if (disk := places.disk(conn, i)) is not None
    ]
    out = across.gives_up(conn, disks, high, kind=kind, rooms=rooms)
    return max(spare, 0), out is not None


def _across_disks(
    conn: sqlite3.Connection, title: Title, high: int | None
) -> tuple[int, bool] | None:
    """What is spare for a title of a library on several disks, and whether titles would be
    removed for a download of *high* bytes; None for any other title."""
    # Imported here, so that a start with downloads off loads no engine.
    from mediaman.domain.engine import placing
    from mediaman.domain.engine.search import context, space

    try:
        unit = context.unit_for(conn, title.key)
        if placing.shared_roots(conn, unit) is None:
            return None
        slots = placing.slots_of(conn, unit)
        spare = max(placing.largest(conn, unit, slots, asked=True) or 0, 0)
        chosen = None
        if high:
            chosen = placing.choose(conn, unit, slots, high, asked=True, rooms=space.Rooms(conn))
    except (EngineError, sqlite3.Error):
        logger.warning("watch.admin_title_room_unread title=%s", title.key, exc_info=True)
        return None
    return spare, bool(chosen and chosen.evicts)


@router.get("/api/watch/admin/title/{ref}/size")
def api_watch_admin_title_size(
    ref: str, seasons: str = "", admin: str = Depends(get_current_admin)
) -> JSONResponse:
    """What a download of the film, or of *seasons* of the show, usually takes, from ``low`` to
    ``high``, and what is ``spare`` for it on its library's disks, beside what is always kept free;
    each None when not known. ``evicts``: older titles would be removed where that is not enough."""
    if not REF_RE.fullmatch(ref) or ref.startswith(("rec-", "pick-")):
        return not_found()
    if seasons and not _SEASONS_RE.fullmatch(seasons):
        return respond_err("invalid", message="Seasons are numbers with a comma between.")
    # Imported here, so that a start with downloads off loads no engine.
    from mediaman.domain.engine import config_store
    from mediaman.domain.engine.search.space import room_in

    picked = {int(n) for n in seasons.split(",")} if seasons else None
    conn = get_db()
    engine = _running_engine()
    title = tracked_title(conn, engine, ref) if engine else None
    settings = _library_settings(conn, ref, title)
    minutes = _minutes(conn, engine, title, ref, picked, now_utc().date().isoformat())
    profile_id = (title.overrides.quality_profile_id if title else None) or (
        settings["profile_id"] if settings else None
    )
    profile = config_store.get_profile(conn, profile_id) if profile_id else None
    usual = _size_range(profile, minutes) if profile and minutes else None
    folder = _folder_of(conn, title, settings)
    free = room_in(conn, folder) if folder else None
    cfg = read_eviction_config(conn)
    keeps = cfg.keep_free_gb * GB if cfg.mode == "on" and engine is not None else 0
    spare = None if free is None else max(free - keeps, 0)
    across = None
    high = usual[1] if usual else None
    if engine is not None and title is not None:
        across = _across_disks(conn, title, high)
    elif engine is not None and settings:
        across = _room_for_new(conn, settings, keeps, high)
    if across is not None:
        spare, evicts = across
    else:
        lacks = usual[1] - (free or 0) + keeps if usual and spare is not None else 0
        evicts = bool(lacks > 0 and keeps and folder and _evicts(conn, folder, lacks, cfg))
    return respond_ok(
        {
            "low": usual[0] if usual else None,
            "high": usual[1] if usual else None,
            "spare": spare,
            "evicts": evicts,
        }
    )


__all__ = ["card_of", "facts_of", "router", "tracked_title"]
