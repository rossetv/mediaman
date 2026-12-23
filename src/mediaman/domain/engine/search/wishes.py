"""The releases found for what is wanted that wait for nothing but room.

A search that finds only releases too large for the space free keeps those it would take. While
they are still what is missing, and would be taken were there room, the evictor makes room for
them on the library's disks, and the search is made again once that room is free: nothing is
fetched on room that is yet to be made. All of it is read from the searches
kept, so a restart forgets no wish and claims none twice.

A copy a person chose in place of a file waits in the same way (``keep``). It is kept as a search
that never ran, so nothing counts it as one, and that very copy is fetched once there is room.
"""

from __future__ import annotations

import json
import posixpath
import sqlite3
import uuid
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any, NamedTuple, cast

from mediaman.domain.engine import failures, state
from mediaman.domain.engine.api import (
    ANOTHER_COPY,
    CHOICE_TAG,
    NO_ROOM_CAME,
    NOT_FETCHED,
    ChoiceWaits,
    DiskUse,
    EpisodeRef,
    GrabRefused,
    Kind,
    Landing,
    LastChoice,
    Release,
    TitleKey,
)
from mediaman.domain.engine.decide import planner, search_state
from mediaman.domain.engine.decide.types import Candidate, Unit
from mediaman.domain.engine.grab import allowance
from mediaman.domain.engine.library.namesakes import FILMS_NOT_THERE_SQL, NOT_THERE_SQL
from mediaman.domain.engine.library.wanted import (
    _EPISODES_FROM,
    _EPISODES_WHERE,
    _MOVIES_FROM,
    _MOVIES_WHERE,
)
from mediaman.domain.engine.live import unwritten
from mediaman.domain.engine.search.context import aired_ids
from mediaman.domain.engine.search.space import Rooms, free_bytes_for, has_room, needed
from mediaman.shared.audit import log_audit
from mediaman.shared.time import parse_iso_utc

#: How long what such a search found is kept, and room is made for it: past the start of the next
#: day, when the daily eviction limit begins again.
KEPT = timedelta(days=1)
#: The same of a copy a person chose in place of a file: no search looks for it again.
CHOSEN_KEPT = timedelta(days=7)
#: The same of one chosen by hand, and where something of what was chosen has no file.
CHOSEN_KEPT_SHORT = timedelta(days=1)
# That a release was kept out for want of room.
_LACKED_ROOM = 'c.rejection LIKE \'%"reason": "no_space"%\''
# How a search ends that was not made to its end, or could not send what it found.
_CUT_SHORT = (
    "unavailable",
    search_state.DAILY_LIMIT,
    search_state.INTERRUPTED,
    "error",
    "client_busy",
    "library_away",
    "not_fetched",
    search_state.UNHEARD,
)
# The last search of each unit, of those that ended for want of room.
_WAITING = (
    "SELECT j.*, c.rank, MAX(c.size_bytes) AS size, c.parsed, c.release_title FROM engine_search_jobs j"
    " JOIN engine_release_candidates c ON c.search_job_id = j.id"
    # Nothing goes for a better copy nobody asked for.
    f" WHERE j.outcome IN (?, ?) AND j.reason NOT IN ('cutoff', '{state.CHOSEN_COPY}')"
    " AND c.rank IS NOT NULL AND c.expires_at > ?"
    # Nor for one there was room for: it was not taken for something else.
    f" AND {_LACKED_ROOM}"
    " AND NOT EXISTS (SELECT 1 FROM engine_search_jobs l WHERE l.kind = j.kind"
    "  AND l.title_id = j.title_id AND l.started_at IS NOT NULL AND l.id > j.id"
    # A search of the whole show and one of a season may have found the same release.
    "  AND (l.season_number IS j.season_number"
    "   OR l.season_number IS NULL OR j.season_number IS NULL))"
    " GROUP BY j.id, c.rank ORDER BY j.id, c.rank"
)
# The copies people chose that are not fetched yet, the longest waiting first.
_CHOSEN = (
    "SELECT j.*, c.rank, c.size_bytes AS size, c.parsed, c.guid, c.indexer_id, c.release_title,"
    " c.published_at, c.expires_at, c.id AS candidate FROM engine_search_jobs j"
    # The first post of it stands for them all.
    " JOIN engine_release_candidates c ON c.id ="
    " (SELECT MIN(p.id) FROM engine_release_candidates p WHERE p.search_job_id = j.id)"
    f" WHERE j.reason = '{state.CHOSEN_COPY}' ORDER BY j.id"
)
_NOT_COMING = "NOT EXISTS (SELECT 1 FROM engine_grab_items i WHERE i.active = 1 AND "


#: A row of the searches kept, or one told as such a row.
type _Row = sqlite3.Row | Mapping[str, Any]

#: Whether the grabber would ask any of the indexers for a release of the title now.
MayFetch = Callable[[Unit, Collection[int]], bool]


@dataclass(frozen=True)
class Chosen:
    """What a person chose, of a wish that is for one copy alone."""

    release: Release
    #: Each episode's title, in the order of the release's.
    episode_titles: tuple[str, ...]
    #: They chose this very release by hand, and not only that another be fetched.
    picked: bool
    since: str
    #: How often it could not be fetched though there was room, and until when it is let be.
    tries: int = 0
    after: str = ""
    #: The posts of it that may still be had, as (indexer id, guid).
    posts: tuple[tuple[int, str], ...] = ()
    #: They chose it from the list of every copy, over the home's own rules.
    by_hand: bool = False
    #: It is to take the place of a file: none was there of a title chosen with nothing to play.
    replaces: bool = True
    #: There was room for it once and it still could not be had.
    late: bool = False


@dataclass(frozen=True)
class Wish:
    unit: Unit
    size: int
    reason: str
    requested_by: int | None
    ref: str
    key: TitleKey
    title: str
    #: The library folder it goes to, the kind of that library, and the title's own folder.
    root: str
    library: str
    folder: str
    #: It may be another title's, so no title goes for it: it waits for room to spare.
    unsure: bool = False
    #: It is to take the place of a file marked for replacement and nobody picked it: no title goes
    #: for that either.
    spared: bool = False
    #: The episodes it brings, or the film.
    slots: frozenset[int] = field(default_factory=frozenset)
    chosen: Chosen | None = None
    #: The search that found it, and its place among what that kept.
    job: int = 0
    rank: int = 0
    name: str = ""
    #: Why it may be another title's, as the end of a sentence; may be empty.
    doubt: str = ""
    #: Of one a person said is the title's: the searches made with room for it, none of which brought
    #: it, and until when no other is made.
    said: bool = False
    tries: int = 0
    after: str = ""


def waiting(
    conn: sqlite3.Connection, now: datetime, may_fetch: MayFetch | None = None
) -> list[Wish]:
    """Every release that waits for room and would be taken now if there were, the longest waiting
    first. What a person said is the title's waits by itself, and nothing else for the same; nothing
    else at all waits for what a chosen copy does."""
    theirs = {
        (one.kind, one.title_id, slot)
        for one in state.waiting_choices(conn, now).values()
        if one.picked
        for slot in one.slots
    }
    found = [
        wish
        for wish in said_yes(conn, now, may_fetch)
        if theirs.isdisjoint((wish.unit.kind, wish.unit.title_id, slot) for slot in wish.slots)
    ]
    held = theirs | {(w.unit.kind, w.unit.title_id, slot) for w in found for slot in w.slots}
    for row in conn.execute(
        _WAITING, (search_state.NO_SPACE, search_state.UNSURE_NO_SPACE, now.isoformat())
    ).fetchall():
        title = _missing(conn, row, now)
        if title is None or not row["size"] or not _is_taken(conn, row, now, may_fetch):
            continue
        wish = _wish(row, title, f"wish-{row['id']}-{row['rank']}")
        if wish.unit.kind == "tv" and allowance.is_spared(conn, wish.slots):
            wish = replace(wish, spared=True)
        if held.isdisjoint((wish.unit.kind, wish.unit.title_id, slot) for slot in wish.slots):
            found.append(wish)
    return found + [
        wish
        for wish, row in _chosen(conn, now)
        if _is_taken(conn, row, now, may_fetch) and not _is_coming(conn, row["kind"], wish.slots)
    ]


def said_yes(
    conn: sqlite3.Connection, now: datetime, may_fetch: MayFetch | None = None
) -> list[Wish]:
    """The releases a person said are their title's that are still to be fetched, by what was kept
    of each as they said so. One that a search looked for where it was, and did not see, waits for
    nothing until another sees it again, nor does one that nothing was heard of for long. A
    season's waits for what of it has not come another way (``_still_to_bring``), while titles may
    go for that (``_makes_room``). Of two
    that bring one episode the one that brings more waits, and the other may once that is gone."""
    found: list[Wish] = []
    there = {row[0] for row in conn.execute("SELECT id FROM engine_indexers")}
    for kind, title_id in state.titles_chosen_for(conn):
        # The last word first, of those that bring as much.
        chosen = reversed(state.chosen_releases(conn, kind, title_id))
        taken: set[int] = set()
        for one in sorted(chosen, key=lambda one: -len(one["episodes"])):
            kept = one.get("wish")
            # A word on it does not have it take the place of a file that came since.
            seen = parse_iso_utc(one.get("seen"))
            if kept is None or (seen is not None and now - seen >= state.CHOICE_LASTS):
                continue
            episodes = _still_to_bring(conn, one) if kind == "tv" else []
            if kind == "tv" and not (episodes and _makes_room(conn, one)):
                continue
            missing = one.get("missing") or [None] * len(kept["posts"])
            posts = [
                post
                for post, since in zip(kept["posts"], missing, strict=True)
                if post["indexer_id"] in there and since is None
            ]
            row = {
                "id": 0,
                "rank": 0,
                "kind": kind,
                "title_id": title_id,
                "season_number": one["season"],
                "parsed": json.dumps({"episode_ids": episodes}),
                "release_title": kept["name"],
                **{k: kept[k] for k in ("size", "reason", "requested_by")},
            }
            title = _missing(conn, row, now)
            if title is None or not _is_taken(conn, row, now, may_fetch, posts):
                continue
            wish = _wish(row, title, kept["ref"])
            if not taken.isdisjoint(wish.slots):
                continue
            taken |= wish.slots
            found.append(
                replace(
                    wish,
                    said=True,
                    tries=kept["tries"],
                    after=kept["after"],
                )
            )
    return found


def _wish(
    row: _Row,
    title: sqlite3.Row,
    ref: str,
    chosen: Chosen | None = None,
    *,
    spared: bool = False,
) -> Wish:
    kind: Kind = row["kind"]
    parsed = json.loads(row["parsed"] or "{}")
    return Wish(
        Unit(kind, row["title_id"], row["season_number"]),
        row["size"],
        row["reason"],
        row["requested_by"],
        ref,
        TitleKey(kind, title["tmdb_id"]),
        title["title"],
        title["root"],
        title["library"],
        posixpath.join(title["root"], title["path"] or ""),
        bool(parsed.get("unsure")),
        spared,
        frozenset(parsed.get("episode_ids") or [row["title_id"]]),
        chosen,
        row["id"],
        row["rank"],
        row["release_title"],
        parsed.get("doubt") or "",
    )


# --- A copy a person chose ------------------------------------------------

#: What History says of a choice that another one by hand took the place of.
_CHOSE_ANOTHER = "You chose another"


def chosen(conn: sqlite3.Connection, now: datetime) -> list[Wish]:
    """Every copy a person chose that is not fetched yet, the longest waiting first."""
    return [wish for wish, _ in _chosen(conn, now)]


def _chosen(conn: sqlite3.Connection, now: datetime) -> list[tuple[Wish, sqlite3.Row]]:
    found = []
    for row in conn.execute(_CHOSEN).fetchall():
        kept = json.loads(row["parsed"])
        title = _chosen_title(conn, row, kept)
        if title is None or _is_fetched(conn, kept["ref"]) or _is_over(conn, row, now):
            continue
        marks = ", ".join("?" for _ in kept["episode_ids"])
        episodes = conn.execute(
            # rationale: only "?" placeholders are interpolated; every value is bound
            "SELECT season_number, episode_number, title FROM engine_episodes"  # nosec B608
            f" WHERE id IN ({marks}) ORDER BY season_number, episode_number",
            kept["episode_ids"],
        ).fetchall()
        release = Release(
            TitleKey(row["kind"], title["tmdb_id"]),
            row["guid"],
            row["indexer_id"],
            "",
            row["release_title"],
            kept["quality"],
            row["size"],
            0,
            tuple(EpisodeRef(e["season_number"], e["episode_number"]) for e in episodes),
        )
        titles = tuple(e["title"] or "" for e in episodes)
        about = Chosen(
            release, titles, kept["picked"], row["created_at"], kept["tries"], kept["after"],
            tuple(p for p, why in _posts(conn, row) if p[0] is not None and not why),
            bool(kept.get("by_hand")), bool(kept["files"]), bool(kept.get("late")),
        )  # fmt: skip
        marked = _is_marked(conn, row["kind"], kept["episode_ids"] or [row["title_id"]])
        wish = _wish(row, title, kept["ref"], about, spared=marked and not kept["picked"])
        found.append((wish, row))
    return found


def _chosen_title(
    conn: sqlite3.Connection, row: sqlite3.Row, kept: Mapping[str, Any]
) -> sqlite3.Row | None:
    """The title of a copy a person chose, while it is in the library and, where it was chosen in
    place of a file, one is there. A film or episode nobody wants any more may still be given
    another copy."""
    kind, title_id, episodes = row["kind"], row["title_id"], kept["episode_ids"]
    replaces = bool(kept["files"])
    marks = ", ".join("?" for _ in episodes)
    found: sqlite3.Row | None = conn.execute(
        "SELECT m.tmdb_id, m.title, m.path, r.path AS root, 'movie' AS library"
        + _MOVIES_FROM
        + " JOIN engine_root_folders r ON r.id = m.root_folder_id"
        " WHERE m.id = ? AND m.evicted_at IS NULL"
        + (" AND m.file_id IS NOT NULL" if replaces else "")
        if kind == "movie"
        # rationale: only "?" placeholders are interpolated; every value is bound
        else "SELECT s.tmdb_id, s.title, s.path, r.path AS root,"  # nosec B608
        " CASE s.series_type WHEN 'anime' THEN 'anime' ELSE 'tv' END AS library"
        + _EPISODES_FROM
        + " JOIN engine_root_folders r ON r.id = s.root_folder_id"
        f" WHERE s.id = ? AND e.id IN ({marks}) AND n.evicted_at IS NULL"
        + (" AND e.file_id IS NOT NULL" if replaces else "")
        + " LIMIT 1",
        (title_id, *episodes),
    ).fetchone()
    return found


def _posts(
    conn: sqlite3.Connection, row: sqlite3.Row
) -> list[tuple[tuple[int, str], frozenset[str]]]:
    """Each post of the chosen copy kept as *row*, as (indexer id, guid), and why it is blocklisted."""
    return [
        (
            (post["indexer_id"], post["guid"]),
            frozenset(
                state.block_reasons(
                    conn, row["kind"], post["release_title"], guid=post["guid"],
                    indexer_id=post["indexer_id"], published_at=post["published_at"],
                    title_id=row["title_id"],
                )
            ),
        )
        for post in conn.execute(
            "SELECT * FROM engine_release_candidates WHERE search_job_id = ? ORDER BY id",
            (row["id"],),
        ).fetchall()
    ]  # fmt: skip


def _is_fetched(conn: sqlite3.Connection, ref: str) -> bool:
    row = conn.execute("SELECT 1 FROM engine_grabs WHERE tracking_id = ?", (ref,)).fetchone()
    return row is not None


def _is_over(conn: sqlite3.Connection, row: sqlite3.Row, now: datetime) -> str:
    """Why nothing waits for the chosen copy kept as *row* any more, "" while something does. It
    takes the place of the very files that were there as it was chosen; where none was, any file
    of it is another copy that came."""
    kept = json.loads(row["parsed"])
    kind, title_id, files = row["kind"], row["title_id"], kept["files"]
    there = _files_there(conn, kind, title_id, kept["episode_ids"])
    slots = [title_id] if kind == "movie" else kept["episode_ids"]
    another = any(there.get(slot, file) != file for slot, file in files.items())
    if another or (there and not files) or _is_coming(conn, kind, slots):
        return ANOTHER_COPY
    if not files.keys() <= there.keys():
        return "the file it was to replace is gone"
    if row["id"] in state.waiting_choices(conn, now):
        return ""
    return NOT_FETCHED if kept.get("late") else NO_ROOM_CAME


def _files_there(
    conn: sqlite3.Connection, kind: str, title_id: int, episodes: Collection[int]
) -> dict[str, int]:
    """The id of the file each of the title's *episodes*, or the film, has, by its own id."""
    if kind == "movie":
        rows = conn.execute("SELECT id, file_id FROM engine_movies WHERE id = ?", (title_id,))
    else:
        marks = ", ".join("?" for _ in episodes)
        rows = conn.execute(
            # rationale: only "?" placeholders are interpolated; every value is bound
            f"SELECT id, file_id FROM engine_episodes WHERE id IN ({marks})",  # nosec B608
            (*episodes,),
        )
    return {str(slot): file for slot, file in rows.fetchall() if file is not None}


def _is_coming(conn: sqlite3.Connection, kind: str, slots: Collection[int]) -> bool:
    """Whether a download of any of the episodes *slots*, or of the film, is on its way."""
    marks = ", ".join("?" for _ in slots)
    item = "movie_id" if kind == "movie" else "episode_id"
    row = conn.execute(
        # rationale: only "?" placeholders are interpolated; every value is bound
        f"SELECT 1 FROM engine_grab_items WHERE active = 1 AND {item} IN ({marks}) LIMIT 1",  # nosec B608
        (*slots,),
    ).fetchone()
    return row is not None


def _kept_for(files: Collection[str], slots: Collection[int], by_hand: bool) -> timedelta:
    """How long a chosen copy of *slots* waits, of which those of *files* have one."""
    return CHOSEN_KEPT if len(files) >= len(slots) and not by_hand else CHOSEN_KEPT_SHORT


def keep(
    conn: sqlite3.Connection,
    unit: Unit,
    candidate: Candidate,
    now: datetime,
    *,
    picked: bool,
    by_hand: bool = False,
) -> str:
    """Keep the copy a person chose, which only want of room keeps out, until it can be fetched;
    one chosen *by_hand* is fetched whatever the home's rules say of it. Returns its ref, which its
    download then has. One a person *picked* takes the place of those that wait for the same, but
    of one chosen by hand only another chosen *by_hand* does.
    Raises ``GrabRefused`` where one is on its way already, where this very choice waits, and where
    it may not take the place of one that waits."""
    slots = set(candidate.episode_ids) or {unit.title_id}
    ref, at = uuid.uuid4().hex, now.isoformat()
    refusal = {"kind": "room", "reason": "no_space", "text": "not enough free space to import it"}
    # Looked at while nothing else writes, so that two presses at once keep one copy.
    with state.own_transaction(conn):
        waits = [
            wish
            for wish in chosen(conn, now)
            if (wish.unit.kind, wish.unit.title_id) == (unit.kind, unit.title_id)
            and not slots.isdisjoint(wish.slots)
        ]
        posts = {(post.indexer_id, post.guid) for post in (candidate, *candidate.fallbacks)}
        again = any(
            (wish.chosen.picked, wish.chosen.by_hand) == (picked, by_hand)
            and not posts.isdisjoint(wish.chosen.posts)
            for wish in waits
            if wish.chosen
        )
        if not by_hand and any(wish.chosen and wish.chosen.by_hand for wish in waits):
            raise ChoiceWaits(f"{candidate.name}: another copy was chosen and waits for room")
        if _is_coming(conn, unit.kind, slots) or again or (waits and not picked):
            raise GrabRefused(f"{candidate.name}: another copy already waits for room")
        for wish in waits:
            if row := _row_of(conn, wish.ref):
                _end(conn, row, now, ANOTHER_COPY, said=_CHOSE_ANOTHER if by_hand else "")
        files = _files_there(conn, unit.kind, unit.title_id, candidate.episode_ids)
        kept = {
            "quality": candidate.quality.name,
            "episode_ids": list(candidate.episode_ids),
            "files": files,
            "ref": ref,
            "picked": picked,
            "by_hand": by_hand,
            "until": (now + _kept_for(files, slots, by_hand)).isoformat(),
            "tries": 0,
            "after": "",
        }
        job = conn.execute(
            # Never started, it is no search of the title.
            "INSERT INTO engine_search_jobs (kind, title_id, season_number, reason, created_at,"
            " finished_at, outcome) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                unit.kind,
                unit.title_id,
                unit.season,
                state.CHOSEN_COPY,
                at,
                at,
                search_state.NO_SPACE,
            ),
        ).lastrowid
        conn.executemany(
            "INSERT INTO engine_release_candidates (search_job_id, guid, indexer_id,"
            " release_title, size_bytes, published_at, parsed, rank, rejection, expires_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?)",
            [
                (
                    job,
                    post.guid,
                    post.indexer_id,
                    post.name,
                    post.size_bytes,
                    post.published_at,
                    json.dumps(kept),
                    json.dumps([refusal]),
                    # Past the time it waits, so that its end is told and not only forgotten.
                    (now + 2 * CHOSEN_KEPT).isoformat(),
                )
                for post in (candidate, *candidate.fallbacks)
            ],
        )
    return ref


def _row_of(conn: sqlite3.Connection, ref: str) -> sqlite3.Row | None:
    rows = conn.execute(_CHOSEN).fetchall()
    return next((row for row in rows if json.loads(row["parsed"])["ref"] == ref), None)


def _forget(conn: sqlite3.Connection, row: sqlite3.Row) -> None:
    conn.execute("DELETE FROM engine_search_jobs WHERE id = ?", (row["id"],))


def end(
    conn: sqlite3.Connection,
    ref: str,
    now: datetime,
    why: str,
    *,
    stopped: bool = True,
    said: str = "",
) -> bool:
    """Wait no more for the chosen copy *ref*, as it was *stopped* or cannot be had, and tell it
    as of a download, and with why it was *said* in History too; False when there is none."""
    row = _row_of(conn, ref)
    if row is None:
        return False
    with state.own_transaction(conn):
        _end(conn, row, now, why, stopped=stopped, said=said)
    return True


def _end(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    now: datetime,
    why: str,
    *,
    stopped: bool = True,
    said: str = "",
) -> None:
    """``end``, of the chosen copy kept as *row*, in the caller's transaction."""
    kept = json.loads(row["parsed"])
    ref = kept["ref"]
    title = state._title(conn, row["kind"], row["title_id"])
    marks = ", ".join("?" for _ in kept["episode_ids"])
    _forget(conn, row)
    if said and title is not None:
        log_audit(
            conn,
            _library_id(conn, row, title),
            "copy_given_up",
            f"Stopped waiting for room for a copy of '{title['title']}':"
            f" {row['release_title']}. {said}.",
        )
    # A download of it that failed has told so itself.
    told = conn.execute("SELECT 1 FROM engine_events WHERE ref = ? LIMIT 1", (ref,)).fetchone()
    if title is not None and not told:
        episodes = conn.execute(
            # rationale: only "?" placeholders are interpolated; every value is bound
            "SELECT season_number, episode_number FROM engine_episodes"  # nosec B608
            f" WHERE id IN ({marks}) ORDER BY season_number, episode_number",
            kept["episode_ids"],
        ).fetchall()
        state._insert_event(
            conn,
            "cancelled" if stopped else "failed",
            now.isoformat(),
            ref=ref,
            grab_id=None,
            title_kind=row["kind"],
            title=title,
            episodes=[(e[0], e[1]) for e in episodes],
            release_name=row["release_title"],
            quality=kept["quality"],
            reason=why,
        )


def _library_id(conn: sqlite3.Connection, row: sqlite3.Row, title: sqlite3.Row) -> str:
    """The library's film or season that the chosen copy kept as *row* is of, as History names it;
    else the title's name."""
    found = conn.execute(
        "SELECT id FROM media_items WHERE tmdb_id = ?"
        " AND (media_type = 'movie') = ? AND (? IS NULL OR season_number = ?) LIMIT 1",
        (title["tmdb_id"], row["kind"] == "movie", row["season_number"], row["season_number"]),
    ).fetchone()
    return str(found["id"]) if found else str(title["title"])


def end_for(
    conn: sqlite3.Connection,
    unit: Unit,
    now: datetime,
    why: str,
    wanted: Callable[[Wish], bool] = lambda _wish: True,
) -> None:
    """``end`` those chosen for the title of *unit* that are *wanted* gone."""
    for wish in chosen(conn, now):
        if (wish.unit.kind, wish.unit.title_id) == (unit.kind, unit.title_id) and wanted(wish):
            end(conn, wish.ref, now, why)


def give_way(conn: sqlite3.Connection, unit: Unit, slots: Collection[int], now: datetime) -> None:
    """``end`` the copies that wait for any of *slots*, as another chosen by hand is coming."""
    # The rows themselves: ``chosen`` leaves out those the download just begun is over for.
    for row in conn.execute(_CHOSEN).fetchall():
        kept = json.loads(row["parsed"])
        held = [row["title_id"]] if row["kind"] == "movie" else kept["episode_ids"]
        same = (row["kind"], row["title_id"]) == (unit.kind, unit.title_id)
        if same and not set(held).isdisjoint(slots):
            end(conn, kept["ref"], now, ANOTHER_COPY, said=_CHOSE_ANOTHER)


def is_sent(conn: sqlite3.Connection, ref: str) -> None:
    """The chosen copy *ref* is a download now."""
    if (row := _row_of(conn, ref)) is not None:
        with state.own_transaction(conn):
            _forget(conn, row)


def put_off(conn: sqlite3.Connection, ref: str, now: datetime) -> None:
    """Try the chosen copy *ref*, which could not be fetched just now, again after a while. Where a
    download of it was begun and failed, it goes on under another ref, as what is fetched in that
    one's place."""
    if (row := _row_of(conn, ref)) is None:
        return
    kept = json.loads(row["parsed"])
    kept["tries"] += 1
    kept["after"] = (now + planner.backoff(kept["tries"])).isoformat()
    if not kept.get("late"):
        # There was room and it was not had: the fetch gets a day from here, this once.
        kept["late"] = True
        kept["until"] = max(kept["until"], (now + CHOSEN_KEPT_SHORT).isoformat())
    with state.own_transaction(conn):
        if _is_fetched(conn, ref):
            kept["ref"] = uuid.uuid4().hex
            if kept.get("by_hand"):
                _follow_choice(conn, ref, kept["ref"])
            conn.execute(
                "UPDATE engine_events SET retrying = 1 WHERE ref = ? AND kind = 'failed'", (ref,)
            )
            conn.execute(
                "UPDATE engine_search_jobs SET created_at = ? WHERE id = ?",
                (now.isoformat(), row["id"]),
            )
        conn.execute(
            "UPDATE engine_release_candidates SET parsed = ? WHERE id = ?",
            (json.dumps(kept), row["candidate"]),
        )


def _is_bad(conn: sqlite3.Connection, row: sqlite3.Row) -> bool:
    """Whether the chosen copy kept as *row* is to be had no more: a post of it is blocklisted for
    what is in it, which the others hold too, or each as its indexer has it no longer."""
    # Imported here: the grabber leads back to this module.
    from mediaman.domain.engine.grab.grabber import GONE, SUSPECT

    whys = [why for _, why in _posts(conn, row)]
    return all(whys) or any(why - {GONE, SUSPECT} for why in whys)


def _said(why: str, kept: Mapping[str, Any], slots: Collection[int]) -> str:
    """What History says of why nothing waits for a copy any more."""
    if why in (NO_ROOM_CAME, NOT_FETCHED):
        days = _kept_for(kept["files"], slots, bool(kept.get("by_hand"))).days
        span = "a day" if days == 1 else f"{days} days"
        if why == NOT_FETCHED:
            return f"There was room for it, but it could not be fetched in {span}"
        return f"There was no room for it in {span}"
    return "Another copy came first" if why == ANOTHER_COPY else ""


def tidy(conn: sqlite3.Connection, now: datetime) -> None:
    """Drop what is kept of the chosen copies that are fetched, or that nothing waits for any
    more: their title or a file they were for is gone or replaced, their release turned out bad,
    or no room came for them in time."""
    for row in conn.execute(_CHOSEN).fetchall():
        kept = json.loads(row["parsed"])
        ref = kept["ref"]
        if _is_fetched(conn, ref):
            is_sent(conn, ref)
        elif why := _is_over(conn, row, now):
            slots = [row["title_id"]] if row["kind"] == "movie" else kept["episode_ids"]
            said = _said(why, kept, slots)
            end(conn, ref, now, why, stopped=why not in (NO_ROOM_CAME, NOT_FETCHED), said=said)
        elif not _chosen_title(conn, row, kept):
            end(conn, ref, now, "what it was to replace is gone")
        elif _is_bad(conn, row):
            why = "a download of it failed before"
            end(conn, ref, now, why, stopped=False, said="A download of it failed before")


# --- The record of the copies chosen by hand ------------------------------


def _choice_id(key: TitleKey, season: int | None) -> str:
    return f"tmdb:{key.tmdb_id}" if key.kind == "movie" else f"tmdb:{key.tmdb_id}:s{season}"


def record_choice(
    conn: sqlite3.Connection,
    unit: Unit,
    key: TitleKey,
    season: int | None,
    release: Release,
    ref: str,
    by: str | None,
) -> None:
    """Keep in History that *by* chose *release*, which holds the episodes it takes, for the film
    or the *season*."""
    title = state._title(conn, unit.kind, unit.title_id)
    takes = ",".join(str(e.number) for e in release.episodes)
    held = f" e:{takes}" if takes else ""
    with state.own_transaction(conn):
        log_audit(
            conn,
            _choice_id(key, season),
            "copy_chosen",
            f"Chose a copy of '{title['title'] if title else ''}': {release.name}. [ref:{ref}{held}]",
            actor=by,
        )


#: What the ``engine_meta`` key of a download that is a choice by hand fetched once more starts with:
#: History, which only grows, knows the choice by the ref it had first.
_BY_HAND = "by_hand:"


def _follow_choice(conn: sqlite3.Connection, ref: str, again: str) -> None:
    """The copy chosen by hand as *ref* is fetched as *again* now."""
    conn.execute("DELETE FROM engine_meta WHERE key = ?", (f"{_BY_HAND}{ref}",))
    conn.execute("INSERT INTO engine_meta (key, value) VALUES (?, '1')", (f"{_BY_HAND}{again}",))
    # Activity follows this from a failed try of the copy to the next.
    conn.execute(
        "INSERT OR REPLACE INTO engine_meta (key, value) VALUES (?, ?)", (f"again:{ref}", again)
    )


def is_by_hand(conn: sqlite3.Connection, ref: str) -> bool:
    """Whether the download *ref* is of a copy chosen by hand."""
    found = conn.execute(
        "SELECT 1 FROM engine_meta WHERE key = ? UNION ALL SELECT 1 FROM audit_log"
        " WHERE action = 'copy_chosen' AND instr(detail, ?) > 0 LIMIT 1",
        (f"{_BY_HAND}{ref}", f" [ref:{ref}"),
    ).fetchone()
    return found is not None


def choose_again(
    conn: sqlite3.Connection, unit: Unit, candidate: Candidate, ref: str, now: datetime
) -> bool:
    """Have the copy chosen by hand whose download *ref* came to nothing fetched once more, as soon
    as there is room. False where another came for it since."""
    try:
        again = keep(conn, unit, candidate, now, picked=True, by_hand=True)
    except GrabRefused:
        return False
    with state.own_transaction(conn):
        _follow_choice(conn, ref, again)
        conn.execute(
            "UPDATE engine_events SET retrying = 1 WHERE ref = ? AND kind = 'failed'", (ref,)
        )
    return True


def last_choice(
    conn: sqlite3.Connection, key: TitleKey, season: int | None, episode: int | None
) -> LastChoice | None:
    """``Engine.last_choice``."""
    if key.kind == "tv" and season is None:
        raise ValueError("a show needs its season")
    chosen = []
    for detail, at in conn.execute(
        "SELECT detail, created_at FROM audit_log WHERE action = 'copy_chosen'"
        " AND media_item_id = ? ORDER BY id DESC",
        (_choice_id(key, season),),
    ):
        tag = CHOICE_TAG.search(detail)
        if tag and (episode is None or str(episode) in (tag["episodes"] or "").split(",")):
            release = detail[: tag.start()].partition("': ")[2].removesuffix(".")
            chosen.append((release, at, tag["ref"]))
    if not chosen:
        return None
    if key.kind == "movie":
        sql = (
            "SELECT g.release_title FROM engine_movies t"
            " JOIN engine_movie_files f ON f.id = t.file_id"
            " JOIN engine_grabs g ON g.id = f.imported_from_grab_id"
            " WHERE t.tmdb_id = ? AND g.picked = 1"
        )
        values: tuple[int | None, ...] = (key.tmdb_id,)
    else:
        sql = (
            "SELECT g.release_title FROM engine_series t"
            " JOIN engine_episodes e ON e.series_id = t.id"
            " JOIN engine_episode_files f ON f.id = e.file_id"
            " JOIN engine_grabs g ON g.id = f.imported_from_grab_id"
            " WHERE t.tmdb_id = ? AND e.season_number = ? AND g.picked = 1"
            " AND (? IS NULL OR e.episode_number = ?)"
        )
        values = (key.tmdb_id, season, episode, episode)
    here = {row[0] for row in conn.execute(sql, values)}
    release, at, ref = chosen[0]
    end = conn.execute(
        "SELECT kind, reason FROM engine_events WHERE ref = ?"
        " AND kind IN ('failed', 'imported', 'cancelled') ORDER BY id DESC LIMIT 1",
        (ref,),
    ).fetchone()
    no_good = end["reason"] if end and end["kind"] == "failed" and release not in here else ""
    return LastChoice(
        release,
        datetime.fromisoformat(at),
        any(name in here for name, _, _ in chosen),
        no_good,
    )


# --- What is waited for ---------------------------------------------------


def _missing(conn: sqlite3.Connection, row: _Row, now: datetime) -> sqlite3.Row | None:
    """The title of the release a search kept as *row*, while it would bring something wanted that
    is out and missing, and nothing of it is on its way already."""
    if row["kind"] == "movie":
        film: sqlite3.Row | None = conn.execute(
            "SELECT m.tmdb_id, m.title, m.path, r.path AS root, 'movie' AS library"
            + _MOVIES_FROM
            + " JOIN engine_root_folders r ON r.id = m.root_folder_id"
            + _MOVIES_WHERE
            + f" AND m.id = ? AND m.file_id IS NULL AND {_NOT_COMING} i.movie_id = m.id)",
            (row["title_id"],),
        ).fetchone()
        return film
    held = json.loads(row["parsed"] or "{}").get("episode_ids") or []
    out = aired_ids(conn, Unit("tv", row["title_id"]), now).intersection(held)
    marks, out_marks = (", ".join("?" for _ in ids) for ids in (held, out))
    show: sqlite3.Row | None = conn.execute(
        "SELECT s.tmdb_id, s.title, s.path, r.path AS root,"
        " CASE s.series_type WHEN 'anime' THEN 'anime' ELSE 'tv' END AS library"
        + _EPISODES_FROM
        + " JOIN engine_root_folders r ON r.id = s.root_folder_id"
        + _EPISODES_WHERE
        + f" AND e.id IN ({out_marks}) AND e.file_id IS NULL"
        + f" AND {_NOT_COMING} i.episode_id IN ({marks})) LIMIT 1",
        (*out, *held),
    ).fetchone()
    return show


def _is_taken(
    conn: sqlite3.Connection,
    row: _Row,
    now: datetime,
    may_fetch: MayFetch | None,
    posts: Sequence[_Row] | None = None,
) -> bool:
    """Whether the search made again for the release kept as *row* would take it, by what kept it
    from a grab since it was found: nothing goes for one that stays where it is. *posts* are those
    of the release, where the search that found them does not hold them."""
    kind, title_id = row["kind"], row["title_id"]
    chosen = row["reason"] == state.CHOSEN_COPY
    pressed = chosen or row["reason"] == "press"
    unit = Unit(kind, title_id, row["season_number"])
    copies = (
        conn.execute(
            "SELECT guid, indexer_id, release_title, published_at FROM engine_release_candidates"
            " WHERE search_job_id = ? AND rank = ?",
            (row["id"], row["rank"]),
        ).fetchall()
        if posts is None
        else posts
    )
    offered = [
        copy["indexer_id"]
        for copy in copies
        if not state.is_blocklisted(
            conn, kind, copy["release_title"], guid=copy["guid"], indexer_id=copy["indexer_id"],
            published_at=copy["published_at"], title_id=title_id,
        )
        and (pressed or not failures.deleted_by_hand(conn, kind, title_id, copy["release_title"]))
    ]  # fmt: skip
    if not offered or (may_fetch is not None and not may_fetch(unit, offered)):
        return False
    held = json.loads(row["parsed"] or "{}").get("episode_ids") or [title_id]
    if _is_left_alone(conn, kind, held):
        # Only the very release a person picked may take the place of such a file.
        return chosen and bool(json.loads(row["parsed"])["picked"])
    if chosen:
        return True
    theirs = (
        state.asked_items(conn, kind, title_id, unit.season)
        if row["reason"] == "retry"
        else frozenset()
    )
    if state.another_copy_of(conn, kind, title_id, theirs) and state.given_up_items(
        conn, kind, title_id
    ).intersection(held):
        return False
    if kind == "movie" or not _own_files(conn, held):
        return True
    if json.loads(row["parsed"] or "{}").get("doubt"):
        return False  # none that may be another title's takes a file's place, chosen or not
    if theirs:
        return allowance.failed_enough(conn, unit).isdisjoint(held)
    return pressed or not allowance.held_back(
        conn, unit, tuple(held), row["size"], now, only_way=True
    )


def _is_left_alone(conn: sqlite3.Connection, kind: str, slots: Collection[int]) -> bool:
    """Whether a file of any of the film or episodes *slots* is one a person keeps."""
    marks = ", ".join("?" for _ in slots)
    titles, files = (
        ("engine_movies", "engine_movie_files")
        if kind == "movie"
        else ("engine_episodes", "engine_episode_files")
    )
    row = conn.execute(
        # rationale: only names of tables and "?" placeholders are interpolated
        f"SELECT 1 FROM {titles} t JOIN {files} f ON f.id = t.file_id WHERE t.id IN ({marks})"  # nosec B608
        " AND f.other_show_state = 'kept' LIMIT 1",
        (*slots,),
    ).fetchone()
    return row is not None


def _is_marked(conn: sqlite3.Connection, kind: str, slots: Collection[int]) -> bool:
    """Whether a file of any of the film or episodes *slots* is marked for replacement."""
    marks = ", ".join("?" for _ in slots)
    titles, not_there = (
        ("engine_movies", FILMS_NOT_THERE_SQL)
        if kind == "movie"
        else ("engine_episodes", NOT_THERE_SQL)
    )
    row = conn.execute(
        # rationale: only names of tables and "?" placeholders are interpolated
        f"SELECT 1 FROM {titles} WHERE id IN ({marks}) AND file_id IN ({not_there}) LIMIT 1",  # nosec B608
        (*slots,),
    ).fetchone()
    return row is not None


def _own_files(conn: sqlite3.Connection, episodes: Collection[int]) -> frozenset[int]:
    """Those of *episodes* that have a file which is not known to be another show's."""
    marks = ", ".join("?" for _ in episodes)
    rows = conn.execute(
        # rationale: only "?" placeholders are interpolated; every value is bound
        "SELECT id FROM engine_episodes WHERE file_id IS NOT NULL"  # nosec B608
        f" AND file_id NOT IN ({NOT_THERE_SQL}) AND id IN ({marks})",
        (*episodes,),
    )
    return frozenset(row[0] for row in rows)


def _still_to_bring(conn: sqlite3.Connection, one: Mapping[str, Any]) -> list[int]:
    """What the choice *one* of a show's release is still to bring: of a season's the episodes with
    no file, and of any other, which may be one file of them all, nothing once one of them has."""
    came = _own_files(conn, one["episodes"])
    return [e for e in one["episodes"] if e not in came] if one.get("pack") or not came else []


def claims(
    conn: sqlite3.Connection, now: datetime, may_fetch: MayFetch | None = None
) -> tuple[tuple[Landing, tuple[DiskUse, ...]], ...]:
    """``Engine.wishes``, of the releases the grabber *may_fetch*. One that a disk outside the
    library has no room for is left out, as room made in the library would not get it fetched, and
    so is one that no title goes for."""
    # Titles go for a copy chosen by hand until it was first to be had, not again after.
    found = [
        w
        for w in waiting(conn, now, may_fetch)
        if not (w.unsure or w.spared or (w.chosen and w.chosen.by_hand and w.chosen.late))
    ]
    rooms = Rooms(conn) if found else None
    out = []
    for wish in found:
        assert rooms is not None
        # The disk of the library first.
        there = rooms.ways(wish.root, wish.library) or ()
        ways = tuple(sorted(there, key=lambda way: way.passing))
        if not ways or not rooms.fits_apart(ways, wish.size):
            continue
        uses = tuple(
            DiskUse(
                way.folder,
                wish.size,
                at_once=needed(way, wish.size),
                passing=way.passing,
                waits=True,
            )
            for way in ways
            if not way.apart
        )
        if uses and not uses[0].passing:
            uses = beside_old_files(conn, wish.unit, wish.slots, wish.root, uses)
        out.append((Landing(wish.ref, wish.key, wish.title, wish.folder, wish.size), uses))
    return tuple(out)


def beside_old_files(
    conn: sqlite3.Connection,
    unit: Unit,
    slots: Collection[int],
    root: str,
    uses: tuple[DiskUse, ...],
) -> tuple[DiskUse, ...]:
    """*uses* with the files that a copy of *slots* takes the place of: they give back their room."""
    if unit.kind == "movie":
        old = conn.execute(
            "SELECT r.path || '/' || t.path || '/' || f.relative_path, 0 FROM engine_movies t"
            " JOIN engine_movie_files f ON f.id = t.file_id"
            " JOIN engine_root_folders r ON r.id = t.root_folder_id WHERE t.id = ?",
            (unit.title_id,),
        ).fetchall()
    else:
        marks = ", ".join("?" for _ in slots)
        old = conn.execute(
            # rationale: only "?" placeholders are interpolated; every value is bound
            "SELECT DISTINCT r.path || '/' || t.path || '/' || f.relative_path,"  # nosec B608
            f" EXISTS (SELECT 1 FROM engine_episodes o WHERE o.file_id = f.id AND o.id NOT IN ({marks}))"
            " FROM engine_episodes e JOIN engine_episode_files f ON f.id = e.file_id"
            " JOIN engine_series t ON t.id = e.series_id"
            f" JOIN engine_root_folders r ON r.id = t.root_folder_id WHERE e.id IN ({marks})",
            (*slots, *slots),
        ).fetchall()
    paths = [(posixpath.normpath(path), bool(shared)) for path, shared in old if path is not None]
    try:
        return unwritten._replacing(lambda: uses, paths, root, ())
    except OSError:
        return uses


class RoomNow(NamedTuple):
    """What a search is made again for, as there is room for it now."""

    #: The episodes, or the film.
    slots: frozenset[int] = frozenset()
    #: The indexers that had a release of it.
    indexers: frozenset[int] = frozenset()


def with_room_now(conn: sqlite3.Connection, unit: Unit, job_id: int) -> RoomNow:
    """What the releases bring that the last search of the unit before *job_id* found and only room
    kept out, and that there is room for by now: titles may have gone for them. Nothing once a
    search since could have had them, which one that an indexer with them did not answer cannot."""
    marks = ", ".join("?" for _ in _CUT_SHORT)
    last = conn.execute(
        # rationale: only "?" placeholders are interpolated; every value is bound
        "SELECT id, outcome FROM engine_search_jobs WHERE kind = ? AND title_id = ?"  # nosec B608
        " AND (season_number IS ? OR season_number IS NULL) AND id < ? AND started_at IS NOT NULL"
        f" AND COALESCE(outcome, '') NOT IN ('', {marks}) ORDER BY id DESC LIMIT 1",
        (unit.kind, unit.title_id, unit.season, job_id, *_CUT_SHORT),
    ).fetchone()
    if last is None or last["outcome"] != search_state.NO_SPACE:
        return RoomNow()
    found = conn.execute(
        "SELECT size_bytes, parsed, indexer_id FROM engine_release_candidates c"
        " WHERE search_job_id = ?"
        f" AND rank IS NOT NULL AND {_LACKED_ROOM}",
        (last["id"],),
    ).fetchall()
    free = free_bytes_for(conn, unit) if found else None
    fits = [row for row in found if has_room(free, row["size_bytes"] or 0)]
    return RoomNow(
        frozenset(
            slot
            for row in fits
            for slot in json.loads(row["parsed"] or "{}").get("episode_ids") or [unit.title_id]
        ),
        frozenset(row["indexer_id"] for row in fits if row["indexer_id"] is not None),
    )


def keep_found(conn: sqlite3.Connection, job_id: int, now: datetime) -> None:
    """Keep what the search *job_id* found as long as what waits for room, though no title goes
    for it."""
    with state.own_transaction(conn):
        conn.execute(
            "UPDATE engine_release_candidates SET expires_at = ? WHERE search_job_id = ?",
            ((now + KEPT).isoformat(), job_id),
        )


def size_found(conn: sqlite3.Connection, unit: Unit) -> int:
    """The size of the release the last search of the unit that ended for want of room would have
    taken, or of the smallest that only room kept out; 0 where that is not kept."""
    row = conn.execute(
        "SELECT c.size_bytes FROM engine_search_jobs j"
        " JOIN engine_release_candidates c ON c.search_job_id = j.id"
        " WHERE j.kind = ? AND j.title_id = ? AND (j.season_number IS ? OR j.season_number IS NULL)"
        f" AND j.outcome = ? AND j.reason != '{state.CHOSEN_COPY}' AND (c.rank IS NOT NULL"
        f' OR (({_LACKED_ROOM} OR c.rejection LIKE \'%"reason": "no_spare_room"%\')'
        "  AND json_array_length(c.rejection) = 1))"
        " ORDER BY j.id DESC, c.rank IS NULL, c.rank, c.size_bytes LIMIT 1",
        (unit.kind, unit.title_id, unit.season, search_state.NO_SPACE),
    ).fetchone()
    return (row[0] or 0) if row else 0


def _makes_room(conn: sqlite3.Connection, one: Mapping[str, Any]) -> bool:
    """Whether titles may go for the choice *one* of a show's release: for a season's, all of which
    has to be fetched, only while half the episodes it was chosen for, or more, have no file. For
    any other, which may be one file of them all, or a season's of before it was noted which it is,
    only while none has."""
    marks = ", ".join("?" for _ in one["episodes"])
    (lacking,) = conn.execute(
        # rationale: only "?" placeholders are interpolated; every value is bound
        f"SELECT COUNT(*) FROM engine_episodes WHERE file_id IS NULL AND id IN ({marks})",  # nosec B608
        tuple(one["episodes"]),
    ).fetchone()
    if not one.get("pack"):
        return bool(lacking == len(one["episodes"]))
    return "of" in one and 2 * lacking >= one["of"]


def spared(conn: sqlite3.Connection, kind: str, title_id: int) -> frozenset[tuple[int | None, str]]:
    """The posts of the releases chosen for the title that no title goes for any more
    (``_makes_room``): they take only room that is free anyway."""
    if kind == "movie":
        return frozenset()
    return frozenset(
        post
        for one in state.chosen_releases(conn, kind, title_id)
        if not _makes_room(conn, one)
        for post in one["copies"]
    )


def _end_choices(conn: sqlite3.Connection, now: datetime) -> None:
    """End each choice of a release for what has come another way, or is not wanted any more, and
    look at once for what of it is still missing. A season's stands for the rest of it."""
    for kind, title_id in state.titles_chosen_for(conn):
        for one in state.chosen_releases(conn, kind, title_id):
            unit = Unit(cast(Kind, kind), title_id, one["season"])
            if kind == "movie":
                sql = "SELECT 1 FROM engine_movies WHERE id = ? AND file_id IS NOT NULL"
                came = conn.execute(sql, (title_id,)).fetchone() is not None
            else:
                left = _still_to_bring(conn, one)
                came = not left
                if left and left != one["episodes"]:
                    state.narrow_chosen(conn, kind, title_id, one["copies"], left)
            wanted = search_state.is_wanted(conn, unit)
            if wanted and not came:
                continue
            state.forget_chosen(conn, kind, title_id, one["copies"])
            if wanted:
                search_state.end_wait(conn, unit, search_state.CHOSEN_OVER)
                search_state.enqueue(conn, unit, "backlog", now.isoformat())


def search_again(
    conn: sqlite3.Connection, now: datetime, fetch: Callable[[Wish], object] = lambda _wish: None
) -> int:
    """Queue again, as it was asked for, each search whose release there is room for by now, and
    have *fetch* take each such copy a person chose; returns how many."""
    tidy(conn, now)
    _end_choices(conn, now)
    found = waiting(conn, now)
    rooms = Rooms(conn) if found else None
    ready: dict[Unit | str, Wish] = {}
    for wish in found:
        assert rooms is not None
        key = wish.ref if wish.chosen else wish.unit
        after = wish.chosen.after if wish.chosen else wish.after
        if key in ready or after > now.isoformat():
            continue
        if wish.unsure or wish.spared:
            there = wish.size <= (allowance.spare_room(conn, wish.unit) or 0)
        else:
            there = has_room(rooms.into(wish.root, wish.library, wish.key), wish.size)
        if there:
            ready[key] = wish
        elif wish.tries:
            _made_with_room(conn, wish, 0, "")  # the next room it gets is looked in at once
    for wish in ready.values():
        if wish.chosen:
            fetch(wish)
            continue
        search_state.enqueue(
            conn, wish.unit, wish.reason, now.isoformat(), requested_by=wish.requested_by
        )
        if wish.said:
            tries = wish.tries + 1
            _made_with_room(conn, wish, tries, (now + planner.backoff(tries)).isoformat())
    return len(ready)


def _made_with_room(conn: sqlite3.Connection, wish: Wish, tries: int, after: str) -> None:
    unit = wish.unit
    state.put_off_chosen(conn, unit.kind, unit.title_id, wish.ref, tries=tries, after=after)
