"""What a download that went wrong leads to: whose fault it was decides what happens next.

* The release's fault (the client failed it on a par, unpack or health check, or the import
  found nothing usable in it): it is blocklisted with every copy of the same post other
  indexers carry, and the next release recent searches found is grabbed at once, or a retry
  search queued. A download that arrived counts one failure for each season (or the movie) it was
  for; a dead post (``articles_missing``) or one that only stood still (``STOOD_STILL``) never
  arrived, and counts nothing.
* Ours, or one that may pass (no space, a permission, a path mapping, an unmounted root folder, a
  folder not there yet): the grab is held with the reason; nothing is blocklisted or counted. It
  goes on, or fails, by itself (importing.watcher).
* A job the download client reports as deleted by hand: the grab is cancelled; nothing is
  blocklisted or counted. Only a person asking takes that release again, and the next search
  waits as after one that took nothing. A job that is merely gone from the client is no proof
  of a deletion: its grab is held for a time, and what it was for is then fetched again.

After ``FAILURE_CAP`` counted failures a season or movie gives up: nothing is
grabbed in the failed one's place, and the planner searches it only weekly. A successful import,
or a person asking for it again, resets the count. Each decision is written in one transaction before anything follows from it, so a
crash never counts a failure twice or loses one; the next grab comes after.

Adapted from Sonarr (https://github.com/Sonarr/Sonarr) and Radarr (https://github.com/Radarr/Radarr),
Download/FailedDownloadService.cs and Download/RedownloadFailedDownloadService.cs, Copyright (c)
Team Sonarr and Team Radarr, GPL-3.0: a failed download blocklists its release and searches for
another at once. Deliberate differences: the twins on other indexers are blocklisted too, the
same upload of unplayable content is refused under another name (``is_blocked``), the next
release comes from recent searches when one is kept, and failures are capped.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace
from datetime import datetime, timedelta
from types import MappingProxyType
from typing import NamedTuple

from mediaman.domain.engine import state
from mediaman.domain.engine.api import DELETED_BY_HAND as DELETED_BY_HAND
from mediaman.domain.engine.clients.base import DownloadJob
from mediaman.domain.engine.decide.rank import merge_twins, name_key
from mediaman.domain.engine.decide.search_state import enqueue
from mediaman.domain.engine.decide.types import TRY_AGAIN, Candidate, TitleContext, Unit
from mediaman.domain.engine.decide.whose import Show
from mediaman.domain.engine.indexers.newznab import NewznabItem
from mediaman.domain.engine.news_server import SET_ASIDE
from mediaman.domain.engine.release.parsed import ParsedRelease, parse_release
from mediaman.domain.engine.release.same import release_key

logger = logging.getLogger(__name__)

#: Grabs the next release for a season or movie whose download failed.
NextRelease = Callable[[Unit], object]

#: Why a grab failed whose download holds no video, or only samples and extras.
NO_VIDEO = "the download holds no video to import"
#: Why a grab whose files are no video failed.
NOT_A_VIDEO = "the download holds no readable video"
#: Why a grab failed whose file was cut short, as NZBGet does when it moves one to a full disk.
CUT_SHORT = "the download's file was cut short as the disk was full"
#: Why a grab failed whose download NZBGet could have gone on with and did not.
STOOD_STILL = "NZBGet stopped working on the download"
#: The reasons that say nothing against a release the first time: it is only blocked for a second.
FORGIVEN_ONCE = (CUT_SHORT, STOOD_STILL)
#: The reasons of a release a person asked for another copy in place of.
_BY_A_PERSON = (state.REFUSED, state.TRIED_ANOTHER)
#: How soon after the first the second must come to say something: months apart they are chance.
AGAIN_WITHIN = timedelta(days=7)
#: Why a grab failed that NZBGet turned away as one it has or had already, with no files of it left.
SKIPPED = "NZBGet skipped it as one it had before"
#: Why a grab failed whose download's videos are not what it is for, or only a part of it.
NOTHING_TO_IMPORT = "the download holds nothing to import"
#: Why a grab is held when nothing says whether its files are good.
UNREAD_RUNTIME = "no file's runtime could be read"
#: The reasons that say what was posted is bad, not that it could not be had: missing articles,
#: a takedown or a password say nothing against a repost. An unread runtime counts only once a
#: person asks for another copy, which is when such a grab is blocklisted at all.
PROVED_BAD = (NO_VIDEO, NOT_A_VIDEO, UNREAD_RUNTIME)
#: From so many downloads of a film or an episode in a row that ended with nothing blamed, as lost ones do, the next
#: waits: a day, then twice as long each time, up to a week.
BLAMELESS_IN_A_ROW = 3
BLAMELESS_WAIT = timedelta(days=1)
BLAMELESS_WAIT_MAX = timedelta(days=7)
#: One group's postings of one release differ in size by at most this share.
_SAME_UPLOAD_SIZE = 0.005

#: Why a pack failed whose videos' names, or its NZB's, say nothing of their episodes.
UNNAMED = "The videos’ names don’t say which episode each one is"
#: The same of one video left alone.
UNNAMED_ONE = "The video’s name doesn’t say which episode it is"
_ONE_NAME = "NZBGet kept 1 of the "
#: ``LIKE`` patterns of these reasons, and of ``one_name``.
CANNOT_TELL = (f"{UNNAMED}%", f"{UNNAMED_ONE}%", f"{_ONE_NAME}%")
#: So many of a season's packs that failed so are enough: only single episodes are taken for it then.
PACKS_UNTOLD = 2

#: Once so many of a release group's downloads for a show were another's, or say so inside, no more
#: of the group's are taken for it, but for one whose own name says it is the show's.
OTHERS_BY_A_GROUP = 3
#: Once so many wrong copies came in a round (``_round``) for an episode that has no file, only what is
#: posted since is taken for it; for one that has a file, and for a season's packs, ``namesakes.TRIES``.
WRONG_CAP = 8
#: Later than any post: what is not to be taken at all for now.
_NEVER = "9999-12-31T00:00:00+00:00"
#: How the reasons of those start.
_ANOTHERS = (state.OTHER_SHOW, state.MAYBE_OTHER_SHOW)

#: How the reason goes on, and how it ends, of a copy that may be another title's and was refused for
#: the good file there alone.
NOTHING_TELLS = "nothing tells it from "
HAS_A_FILE = " has a file"
_FOR_THE_FILE = f"{state.MAYBE_OTHER_SHOW}{NOTHING_TELLS}%{HAS_A_FILE}"


class BadUploads(NamedTuple):
    """The releases of a title that are refused whoever posts them, by ``release_key``."""

    #: The sizes of the unplayable ones.
    broken: dict[tuple[str, ...], list[int]]
    #: The sizes, where known, of those that were another title's, or may be, with any year in the name.
    others: dict[tuple[str, ...], list[int]]
    #: Of a show's episodes ``_shut``.
    shut: dict[int, str]
    #: Of its seasons those whose packs are, as ``_shut_packs``.
    packs: dict[int, str]
    #: The size, and when the entry was made, of each that came to nothing and was not another title's.
    dropped: Mapping[tuple[str, ...], list[tuple[int, str]]] = MappingProxyType({})
    #: Those a person asked for another copy in place of.
    refused: frozenset[tuple[str, ...]] = frozenset()


def articles_missing(job: DownloadJob) -> bool:
    """Whether the client failed *job* because articles of it are gone, so that it never arrived:
    given up for its health, or not repaired or unpacked with some missing."""
    said = set(job.message.split("; "))
    if "deleted HEALTH" in said:
        return True
    unmade = said & {"par FAILURE", "unpack FAILURE"}
    return bool(unmade) and job.articles_failed > 0 and "marked bad" not in said


def release_failed(
    conn: sqlite3.Connection,
    grab_id: int,
    reason: str,
    *,
    now: str,
    next_release: NextRelease | None = None,
    dead: bool = False,
) -> list[int] | None:
    """The grab's release is bad: fail and blocklist it with its twins, count the failure unless
    it never arrived (*dead*, or it stood still), then
    hand each season or movie that has not given up to *next_release* (a retry search is
    queued for it without one, or when it raises), flag the failed event as retrying when
    another grab now holds what this one held. Returns the seasons (-1 for a movie) that gave up;
    None when the grab could not fail from where it is, and then nothing follows."""
    grab = state.get_grab(conn, grab_id)
    if grab is None:
        return None
    # Once is the disk's or the client's doing; again, it was posted so.
    blamed = reason not in FORGIVEN_ONCE or _ended_so_before(conn, grab, reason, now)
    gave_up = state.fail_release(
        conn,
        grab_id,
        now,
        error=reason,
        blocklist=_blocklist_entries(conn, grab) if blamed else (),
        counted=blamed and not dead and reason != STOOD_STILL and _is_counted(conn, grab, reason),
    )
    if gave_up is None:
        return None
    done = "failed and was blocklisted" if blamed else "failed"
    logger.info("the download of %s %s: %s", grab["release_title"], done, reason)
    stopped: list[Unit] = []
    try:
        stopped = _stop_those_like(conn, grab, reason, now)
    except Exception:
        # rationale: what is under way is judged as it comes in too, and the next must follow.
        logger.exception("stopping the others like %s failed", grab["release_title"])
    if not _is_left(conn, grab, reason):
        grab_next(conn, grab_id, now=now, next_release=next_release)
    for unit in stopped:
        if not _given_up(conn, unit.kind, unit.title_id, unit.season or 0):
            _next(conn, unit, now, next_release)
    try:
        state.mark_retrying(conn, grab_id)
    except sqlite3.Error:
        # Only a display flag: losing it must not lose the gave-up result.
        logger.exception(
            "flagging the failed download of %s as retrying failed", grab["release_title"]
        )
    return gave_up


def lift_refusals(conn: sqlite3.Connection, now: str) -> int:
    """Take off the blocklist what was refused for the good file there alone, where that file is gone
    or being replaced since and so counts as none; no longer count those failures, and have what they
    were for searched for again. Returns how many downloads that was. So are those refused for their
    length alone that agree on it, each once (``_free_for_their_length``).

    None is lifted while any file of what it was for still counts, so it cannot be refused so again
    and lifted again."""
    lifted = 0
    units: set[tuple[str, int, int]] = set()
    with state.own_transaction(conn):
        for grab in conn.execute(
            # A failure and its blocklist entries are written with one time.
            "SELECT DISTINCT g.* FROM engine_blocklist b JOIN engine_grabs g ON g.kind = b.kind"
            " AND g.title_id = b.title_id AND g.state_since = b.created_at"
            " AND g.last_error = b.reason WHERE g.state = 'failed' AND b.reason LIKE ?",
            (_FOR_THE_FILE,),
        ).fetchall():
            if not any(_files_there(conn, grab)):
                state.forget_failure(conn, grab)
                units.update(state.grab_units(conn, grab["id"]))
                lifted += 1
    for grab in _free_for_their_length(conn):
        units.update(state.grab_units(conn, grab["id"]))
        lifted += 1
    for kind, title_id, season in sorted(units):
        if not _given_up(conn, kind, title_id, season):
            _next(conn, Unit(kind, title_id, None if kind == "movie" else season), now, None)  # type: ignore[arg-type]
    return lifted


def _free_for_their_length(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Take off the blocklist the releases refused for their length alone that run as long as another
    of the title does, where no file there counts: what is listed is wrong then. Returns the
    downloads they were refused as."""
    # Imported here: these lead back to this module.
    from mediaman.domain.engine.importing.select import agree
    from mediaman.domain.engine.library.namesakes import films, namesakes

    freed = []
    for grab in conn.execute(
        "SELECT * FROM engine_grabs g WHERE g.state = 'failed' AND g.ran IS NOT NULL AND EXISTS ("
        "SELECT 1 FROM engine_blocklist b WHERE b.kind = g.kind AND b.title_id = g.title_id"
        " AND b.release_title = g.release_title AND b.reason LIKE ?)",
        (f"{NOTHING_TO_IMPORT}%",),
    ).fetchall():
        kind, title_id = grab["kind"], grab["title_id"]
        kept = state.kept_lengths(conn, kind, title_id)
        own = next(ran for grab_id, _, ran in kept if grab_id == grab["id"])
        alike = any(
            mine.items == theirs.items
            and agree(mine.seconds, theirs.seconds)
            and are_independent(kind, (grab["release_title"], mine.size), (release, theirs.size))
            for _, release, ran in kept
            for theirs in ran
            for mine in own
        )
        # Where another show or film has the name, it does not say which of them it is.
        shared = namesakes(conn, title_id) if kind == "tv" else films(conn, title_id)[1:]
        if not alike or shared:
            continue
        if not any(_files_there(conn, grab)) and state.free_length(conn, grab["id"]):
            freed.append(grab)
    return freed


def _files_there(conn: sqlite3.Connection, grab: sqlite3.Row) -> list[bool]:
    """Of each file there of what *grab* was for, whether it counts: one being replaced does not."""
    # Imported here: it leads back to this module.
    from mediaman.domain.engine.library import namesakes, store

    film = grab["kind"] == "movie"
    marked = namesakes.marked(conn, films=film)
    items = [
        (store.get_movie if film else store.get_episode)(conn, slot)
        for slot in state.grab_slots(conn, grab["id"])
    ]
    return [
        marked.get(item["file_id"]) not in namesakes.NOT_THERE
        for item in items
        if item is not None and item["file_id"] is not None
    ]


def _is_counted(conn: sqlite3.Connection, grab: sqlite3.Row, reason: str) -> bool:
    """Whether a download that arrived and failed for *reason* counts towards giving up. A wrong copy
    does not where all it was for has a file that is being replaced: they play on, and are bounded
    each for itself."""
    if grab["kind"] == "movie" or not reason.startswith(_ANOTHERS):
        return True
    there = _files_there(conn, grab)
    return any(there) or len(there) < len(state.grab_slots(conn, grab["id"]))


def recount_give_ups(conn: sqlite3.Connection, now: str) -> int:
    """Once: take back each give-up that what arrived and failed since the title was last asked for
    is too little for, as dead posts were counted before. Returns how many."""
    with state.own_transaction(conn):
        if not conn.execute(
            "INSERT OR IGNORE INTO engine_meta (key, value) VALUES ('give_ups_recounted', ?)",
            (now,),
        ).rowcount:
            return 0
        back = []
        for a in conn.execute(
            f"SELECT * FROM engine_wanted_attempts a WHERE {state.GAVE_UP_SQL}"
        ).fetchall():
            unit = (a["kind"], a["title_id"], a["season_number"])
            failed = conn.execute(
                "SELECT DISTINCT g.* FROM engine_grabs g JOIN engine_grab_items i ON i.grab_id = g.id"
                " LEFT JOIN engine_episodes e ON e.id = i.episode_id WHERE g.kind = ?"
                " AND g.title_id = ? AND COALESCE(e.season_number, -1) = ? AND g.state = 'failed'"
                " AND NOT g.our_fault AND g.origin != 'upgrade' AND g.state_since >= ?",
                (*unit, a["reset_at"] or ""),
            ).fetchall()
            count = sum(
                grab["last_error"] != STOOD_STILL
                and "deleted HEALTH" not in (grab["last_error"] or "").split("; ")
                and _is_counted(conn, grab, grab["last_error"] or "")
                for grab in failed
            )
            if count < state.FAILURE_CAP:
                conn.execute(
                    "UPDATE engine_wanted_attempts SET failures = ?, gave_up_at = NULL"
                    " WHERE kind = ? AND title_id = ? AND season_number = ?",
                    (count, *unit),
                )
                back.append(unit)
    for kind, title_id, season in back:
        _next(conn, Unit(kind, title_id, None if kind == "movie" else season), now, None)
    return len(back)


def _ended_so_before(conn: sqlite3.Connection, grab: sqlite3.Row, reason: str, now: str) -> bool:
    """Whether another download of the same release for the title failed for *reason* within
    ``AGAIN_WITHIN``."""
    since = (datetime.fromisoformat(now) - AGAIN_WITHIN).isoformat()
    return (
        conn.execute(
            "SELECT 1 FROM engine_grabs WHERE kind = ? AND title_id = ? AND release_title = ?"
            " AND id != ? AND last_error = ? AND state_since > ? LIMIT 1",
            (grab["kind"], grab["title_id"], grab["release_title"], grab["id"], reason, since),
        ).fetchone()
        is not None
    )


def another_stood_still(conn: sqlite3.Connection, release: str) -> bool:
    """Whether a download of another release than *release*, of any title, stood still and none was
    imported since."""
    found = conn.execute(
        "SELECT 1 FROM engine_grabs WHERE state = 'failed' AND last_error = ?"
        " AND release_title != ? AND state_since > COALESCE("
        "(SELECT MAX(state_since) FROM engine_grabs WHERE state = 'imported'), '') LIMIT 1",
        (STOOD_STILL, release),
    ).fetchone()
    return found is not None


def one_name(count: int) -> str:
    """Why a pack failed whose *count* videos NZBGet renamed to one name, each over the last."""
    return f"{_ONE_NAME}{count} videos: it gave them all one name"


def cannot_tell(reason: str) -> bool:
    """Whether *reason* is one of those of ``CANNOT_TELL``."""
    return reason.startswith(tuple(pattern[:-1] for pattern in CANNOT_TELL))


def set_aside(conn: sqlite3.Connection, grab_id: int, reason: str, *, now: str) -> bool:
    """Fail the grab as ours and blocklist its release for a time, with nothing counted: one the
    news server gave nothing of until it is given back (news_server), a ``SKIPPED`` one for as long
    as one that is gone (grabber). False when the grab could not fail from where it is."""
    grab = state.get_grab(conn, grab_id)
    if grab is None:
        return False
    entries = _blocklist_entries(conn, grab)
    failed = state.fail_release(conn, grab_id, now, error=reason, blocklist=entries, ours=True)
    return failed is not None


def blameless(
    conn: sqlite3.Connection,
    grab_id: int,
    reason: str,
    *,
    now: str,
    next_release: NextRelease | None = None,
) -> None:
    """Fail the grab for *reason*, which says nothing against its release: nothing is blocklisted
    or counted, and the next one grabbed may be the same. While nothing can be put in the library
    the next is left to the planner, which tries one title at a time then."""
    # Imported here: the importer imports this module.
    from mediaman.domain.engine.importing.run import cannot_file

    if state.fail_release(conn, grab_id, now, error=reason, ours=True) is None:
        return
    if not cannot_file(conn):
        grab_next(conn, grab_id, now=now, next_release=next_release)
    else:
        _choose_again(conn, grab_id, now)


def skipped(
    conn: sqlite3.Connection, grab_id: int, *, now: str, next_release: NextRelease | None = None
) -> None:
    """The client turned the grab's download away as a duplicate: the same release is sent once
    more, and left out for a time when that ended so too."""
    grab = state.get_grab(conn, grab_id)
    if grab is None:
        return
    if not _ended_so_before(conn, grab, SKIPPED, now):
        blameless(conn, grab_id, SKIPPED, now=now, next_release=next_release)
    elif set_aside(conn, grab_id, SKIPPED, now=now):
        grab_next(conn, grab_id, now=now, next_release=next_release)


def _blameless_so_far(conn: sqlite3.Connection, grab_id: int) -> tuple[int, str]:
    """How many in a row that the client had of the film, or of an episode the grab is for, ended
    with nothing blamed (``blameless``), and when the last did. One of it that is imported, or a
    person asking for it again, begins the count anew."""
    row = conn.execute(
        "SELECT COUNT(*), MAX(g.state_since) FROM engine_grab_items own"
        " JOIN engine_grab_items i ON i.episode_id = own.episode_id OR i.movie_id = own.movie_id"
        " JOIN engine_grabs g ON g.id = i.grab_id"
        " LEFT JOIN engine_episodes e ON e.id = own.episode_id"
        " LEFT JOIN engine_meta m ON m.key = 'wrong_from:' || e.series_id || ':' || e.season_number"
        " LEFT JOIN engine_wanted_attempts a ON a.kind = 'movie' AND a.title_id = own.movie_id"
        " WHERE own.grab_id = ? AND g.state = 'failed' AND g.our_fault = 1"
        " AND g.client_job_id IS NOT NULL AND g.last_error NOT IN (?, ?)"
        " AND g.state_since > COALESCE(m.value, a.reset_at, '')"
        " AND NOT EXISTS (SELECT 1 FROM engine_grab_items o JOIN engine_grabs d ON d.id = o.grab_id"
        " WHERE (o.episode_id = own.episode_id OR o.movie_id = own.movie_id)"
        " AND d.state = 'imported' AND d.state_since >= g.state_since)"
        " GROUP BY own.rowid ORDER BY 1 DESC, 2 DESC LIMIT 1",
        (grab_id, SKIPPED, SET_ASIDE),
    ).fetchone()
    return (0, "") if row is None else (row[0], row[1])


def may_stand(conn: sqlite3.Connection, grab_id: int) -> bool:
    """Whether the grab, should it come to a stop, may be left as it is for days (``next_waits``)."""
    return _blameless_so_far(conn, grab_id)[0] + 1 >= BLAMELESS_IN_A_ROW


def next_waits(conn: sqlite3.Connection, grab_id: int, *, now: str) -> bool:
    """Whether the grab is to end later, as too many in a row ended with nothing blamed
    (``_blameless_so_far``) and the wait since the last is not over."""
    ended, last = _blameless_so_far(conn, grab_id)
    over = ended + 1 - BLAMELESS_IN_A_ROW
    if over < 0:
        return False
    wait = min(BLAMELESS_WAIT * 2 ** min(over, 10), BLAMELESS_WAIT_MAX)
    # One that ended in what is the future now was taken before the clock was set back.
    since = datetime.fromisoformat(now) - datetime.fromisoformat(last)
    return timedelta(0) <= since < wait


def grab_next(
    conn: sqlite3.Connection, grab_id: int, *, now: str, next_release: NextRelease | None
) -> None:
    """Have the next release grabbed for each season, or the movie, of a failed grab that has
    not given up; the same one where a person chose it by hand and nothing speaks against it."""
    if _choose_again(conn, grab_id, now):
        return
    for kind, title_id, season in state.grab_units(conn, grab_id):
        if _given_up(conn, kind, title_id, season):
            continue  # searched weekly only, by the planner
        unit = Unit(kind, title_id, None if kind == "movie" else season)  # type: ignore[arg-type]
        _next(conn, unit, now, next_release)


def _choose_again(conn: sqlite3.Connection, grab_id: int, now: str) -> bool:
    """Whether the failed grab is of a copy a person chose by hand, over rules that keep a search
    from taking it again, and it is to be fetched once more, as its release is not blocked."""
    # Imported here: it leads back to this module.
    from mediaman.domain.engine.search import wishes

    grab = state.get_grab(conn, grab_id)
    if grab is None or grab["guid"] is None or grab["indexer_id"] is None:
        return False
    kind, title_id, name = grab["kind"], grab["title_id"], grab["release_title"]
    own = {"guid": grab["guid"], "indexer_id": grab["indexer_id"], "title_id": title_id}
    if not wishes.is_by_hand(conn, grab["tracking_id"]) or state.is_blocklisted(
        conn, kind, name, **own
    ):
        return False
    copy, *others = (_candidate(entry, kind) for entry in _blocklist_entries(conn, grab))
    held = tuple(sorted(state.grab_slots(conn, grab_id))) if kind == "tv" else ()
    seasons = {season for _, _, season in state.grab_units(conn, grab_id)}
    unit = Unit(kind, title_id, min(seasons) if kind == "tv" and len(seasons) == 1 else None)
    return wishes.choose_again(
        conn, unit, replace(copy, episode_ids=held, fallbacks=tuple(others)), grab["tracking_id"],
        datetime.fromisoformat(now),
    )  # fmt: skip


def hold(conn: sqlite3.Connection, grab_id: int, reason: str, *, now: str) -> bool:
    """A fault of ours stops the grab: hold it with *reason*, with nothing blocklisted or
    counted. The admin is told when the hold begins or its reason changes, not again on each
    retry that ends the same way. False when the grab cannot be held from where it is."""
    row = state.get_grab(conn, grab_id)
    if row is None:
        return False
    # A queued grab is held by way of the download it was about to start.
    via = "downloading" if row["state"] == "queued" else None
    if "held" not in state.GRAB_TRANSITIONS[via or row["state"]]:
        return False
    news = not (row["our_fault"] and row["last_error"] == reason)
    try:
        if via is not None:
            state.set_grab_state(conn, grab_id, via, now)
        state.set_grab_state(conn, grab_id, "held", now, error=reason, our_fault=True)
    except (ValueError, LookupError):
        return False  # moved on since it was read
    if news:
        logger.warning("the download of %s is held: %s", row["release_title"], reason)
    return True


def job_deleted(conn: sqlite3.Connection, grab_id: int, *, now: str) -> bool:
    """The download client reports the grab's job as deleted by hand: cancel the grab, with nothing
    blocklisted or counted, so what it was for stays wanted. False when the grab is past
    downloading (or finished), and then it is left as it is."""
    if not state.cancel_grab(conn, grab_id, now, error=DELETED_BY_HAND):
        return False
    for kind, title_id, season in state.grab_units(conn, grab_id):
        # Recorded as a search: the wait before the next one runs from the last.
        job_id = state.open_search_job(
            conn,
            kind,
            title_id,
            "backlog",
            now,
            season_number=None if kind == "movie" else season,
        )
        state.finish_search_job(conn, job_id, "deleted_by_hand", now)
    return True


def deleted_by_hand(conn: sqlite3.Connection, kind: str, title_id: int, release: str) -> bool:
    """Whether the title's latest download of *release* was deleted by hand in the client."""
    key = name_key(release)
    rows = conn.execute(
        "SELECT release_title, state, last_error FROM engine_grabs"
        " WHERE kind = ? AND title_id = ? ORDER BY id DESC",
        (kind, title_id),
    )
    for name, how, error in rows:
        if name_key(name) == key:
            return bool(how == "cancelled" and error == DELETED_BY_HAND)
    return False


def bad_uploads(conn: sqlite3.Connection, kind: str, title_id: int) -> BadUploads:
    """The title's releases that came to nothing or were another title's, read once for a pass of
    judging."""
    # Imported here: it leads back to this module.
    from mediaman.domain.engine.grab.grabber import GONE, SUSPECT

    # These say nothing of the post itself, which another may well have whole.
    not_the_post = (GONE, SUSPECT, SKIPPED, SET_ASIDE)
    broken: dict[tuple[str, ...], list[int]] = {}
    dropped: dict[tuple[str, ...], list[tuple[int, str]]] = {}
    refused: set[tuple[str, ...]] = set()
    for title, size, reason, made in conn.execute(
        "SELECT release_title, size_bytes, reason, created_at FROM engine_blocklist WHERE kind = ?"
        " AND title_id = ? AND reason NOT LIKE ? AND reason NOT LIKE ?",
        (kind, title_id, *(f"{start}%" for start in _ANOTHERS)),
    ):
        if reason in _BY_A_PERSON:
            refused.add(release_key(title, with_year=True))
            continue
        if size is None:
            continue
        if reason in PROVED_BAD:
            broken.setdefault(release_key(title), []).append(size)
        if reason not in not_the_post:
            dropped.setdefault(release_key(title, with_year=True), []).append((size, made))
    others: dict[tuple[str, ...], list[int]] = {}
    for title, size in conn.execute(
        "SELECT release_title, size_bytes FROM engine_blocklist WHERE kind = ? AND title_id = ?"
        " AND (reason LIKE ? OR reason LIKE ?)",
        (kind, title_id, *(f"{start}%" for start in _ANOTHERS)),
    ):
        others.setdefault(release_key(title, with_year=True), []).extend([size] if size else [])
    if kind == "movie":
        return BadUploads(broken, others, {}, {}, dropped, frozenset(refused))
    shut, packs = _shut(conn, title_id), _shut_packs(conn, title_id)
    return BadUploads(broken, others, shut, packs, dropped, frozenset(refused))


def _names_another(conn: sqlite3.Connection, series_id: int) -> Callable[[str], str | None]:
    """Tells which other show of the series' name the reason a download was blocked for names; None
    where it names none, as for a file there that stays."""
    # Imported here: it leads back to this module.
    from mediaman.domain.engine.library import namesakes

    ours = conn.execute(
        "SELECT title, year FROM engine_series WHERE id = ?", (series_id,)
    ).fetchone()
    label = "" if ours is None else Show(*ours).label
    others = {show.label for show in namesakes.namesakes(conn, series_id)} - {label}
    longest = sorted(others, key=len, reverse=True)

    def named(reason: str) -> str | None:
        # The show's own label may hold that of one whose year is not known.
        return next(
            (o for o in longest if o in (reason.replace(label, "") if o in label else reason)), None
        )

    return named


def seasons_with_wrong_copies(
    conn: sqlite3.Connection, series_id: int | None = None
) -> frozenset[tuple[int, int]]:
    """The seasons that only a release that says whose it is is taken for: none, however many wrong
    copies came. What was wrong teaches of its release group and its name (``groups_of_others``,
    ``BadUploads``), and each episode has a bound of its own (``_shut``)."""
    return frozenset()


def _round(conn: sqlite3.Connection, series_id: int) -> str:
    """From when the wrong copies of the show count: ``namesakes.REST`` before its latest search, so
    that a search a week after them tries again."""
    # Imported here: it leads back to this module.
    from mediaman.domain.engine.library import namesakes

    (latest,) = conn.execute(
        "SELECT MAX(started_at) FROM engine_search_jobs WHERE kind = 'tv' AND title_id = ?",
        (series_id,),
    ).fetchone()
    return (datetime.fromisoformat(latest) - namesakes.REST).isoformat() if latest else ""


def _is_pack(parsed: ParsedRelease) -> bool:
    """Whether a release brings a whole season, or more episodes than have their turn at once: "E01-E22"
    is as much a pack as "S01"."""
    # Imported here: it leads back to this module.
    from mediaman.domain.engine.library import namesakes

    series = parsed.series
    return series is not None and (
        series.is_full_season
        or max(len(series.episodes), len(series.absolute_episodes)) > namesakes.AT_ONCE
    )


def _shut_packs(conn: sqlite3.Connection, series_id: int) -> dict[int, str]:
    """The seasons of which only a pack posted after the time given is taken, as so many of this
    round were wrong. An episode whose turn has just come opens no season to more of them."""
    # Imported here: it leads back to this module.
    from mediaman.domain.engine.library import namesakes

    since, came = "", dict[int, list[str]]()
    for season, release, at in state.wrong_releases(conn, series_id):
        since = since or _round(conn, series_id)
        if at >= since and _is_pack(parse_release(release, "tv")):
            came.setdefault(season, []).append(at)
    return {season: at[-1] for season, at in came.items() if len(at) >= namesakes.TRIES}


def _shut(conn: sqlite3.Connection, series_id: int) -> dict[int, str]:
    """The episodes of the show for which only what is posted after the time given is taken: so many
    copies that came were wrong, or its file waits for its turn to be replaced."""
    # Imported here: it leads back to this module.
    from mediaman.domain.engine.library import namesakes

    wrong, turns = state.wrong_copies(conn, series_id), namesakes.turns(conn, series_id)
    if not wrong and not turns:
        return {}
    asked, began = state.asked_anew(conn, series_id), _round(conn, series_id)
    shut = {}
    for row in conn.execute(
        "SELECT e.id, e.season_number, e.file_id, f.added_at, f.other_show_state AS state"
        " FROM engine_episodes e LEFT JOIN engine_episode_files f ON f.id = e.file_id"
        " WHERE e.series_id = ?",
        (series_id,),
    ):
        since = began if row["file_id"] is None else row["added_at"]
        turn = turns.get(row["file_id"]) if row["state"] in namesakes.NOT_THERE else None
        if turn is not None:
            waits = turn.ended or _NEVER
            # A person who asks for the season since does not wait for a turn.
            if turn.since is None and asked.get(row["season_number"], "") <= (
                turn.ended or turn.seen
            ):
                shut[row["id"]] = waits
                continue
            since = turn.since or ""
        came = [at for at in wrong.get(row["id"], ()) if at >= since]
        if len(came) >= (WRONG_CAP if row["file_id"] is None else namesakes.TRIES):
            shut[row["id"]] = came[-1]
    return shut


def groups_of_others(conn: sqlite3.Connection, series_id: int) -> dict[str, str]:
    """The release groups, in lower case, ``OTHERS_BY_A_GROUP`` of whose downloads for the show were
    another's, or may be by a reason that names it, with that show; not counting one a person said
    is the show's, nor any group a file of the show is by which its name proves to be the
    show's, or a person said is."""
    rows = conn.execute(
        "SELECT release_title, reason FROM engine_blocklist WHERE kind = 'tv' AND title_id = ?"
        # Not those refused for the file there alone, which say nothing of the group.
        " AND (reason LIKE ? OR reason LIKE ?) AND reason NOT LIKE ?",
        (series_id, *(f"{start}%" for start in _ANOTHERS), _FOR_THE_FILE),
    ).fetchall()
    if len(rows) < OTHERS_BY_A_GROUP:
        return {}
    # Imported here: it leads back to this module.
    from mediaman.domain.engine.library import namesakes

    named = _names_another(conn, series_id)
    said = {
        name_key(name)
        for (name,) in conn.execute(
            "SELECT release_title FROM engine_grabs WHERE kind = 'tv' AND title_id = ?"
            " AND picked = 1",
            (series_id,),
        )
    }
    held: dict[str, dict[str, str]] = {}
    for release, reason in rows:
        other = None if name_key(release) in said else named(reason)
        group = parse_release(release, "tv").release_group
        if other and group:
            # The same release is blocked once for each indexer that has it.
            held.setdefault(group.casefold(), {})[name_key(release)] = other
    found = {g: next(iter(by.values())) for g, by in held.items() if len(by) >= OTHERS_BY_A_GROUP}
    for file in namesakes.files_of(conn, series_id) if found else ():
        own = file.kept or file.proved or file.row["picked"]
        if own and file.row["other_show_state"] not in namesakes.NOT_THERE:
            found.pop((file.row["release_group"] or "").casefold(), None)
    return found


def _stop_those_like(
    conn: sqlite3.Connection, grab: sqlite3.Row, reason: str, now: str
) -> list[Unit]:
    """Stop the show's downloads that would be refused now for others like them, as *grab*, over for
    *reason*, may have been the one too many: none a person picked. The watcher takes their
    jobs out of the client. Returns the other seasons they were for."""
    if not reason.startswith(_ANOTHERS):
        return []
    # Imported here: these lead back to this module.
    from mediaman.domain.engine.decide.candidate import build_candidate
    from mediaman.domain.engine.decide.specs import only_picked
    from mediaman.domain.engine.search.context import load_context

    under_way = conn.execute(
        "SELECT * FROM engine_grabs WHERE kind = 'tv' AND title_id = ?"
        " AND state IN ('sending', 'queued', 'downloading') AND picked = 0",
        (grab["title_id"],),
    ).fetchall()
    if not under_way:
        return []
    ctx = load_context(conn, Unit("tv", grab["title_id"]), datetime.fromisoformat(now))
    units = []
    for other in under_way:
        entry = {**dict(other), "indexer_id": other["indexer_id"] or 0}
        if only_picked(build_candidate(_candidate(entry, "tv").item, ctx), ctx) and (
            state.cancel_grab(conn, other["id"], now, error=state.LIKE_ANOTHERS)
        ):
            logger.info("%s is stopped: %s", other["release_title"], state.LIKE_ANOTHERS)
            units += state.grab_units(conn, other["id"])
    own = state.grab_units(conn, grab["id"])
    return [Unit("tv", title, season) for _, title, season in sorted(set(units) - set(own))]


def is_blocked(
    conn: sqlite3.Connection, ctx: TitleContext, candidate: Candidate, bad: BadUploads
) -> bool:
    """Whether the blocklist holds *candidate*: the release itself, or one of *bad* posted again,
    which would be as broken, or as much another title's unless a person said it is not."""
    if state.is_blocklisted(
        conn,
        ctx.unit.kind,
        candidate.name,
        guid=candidate.guid,
        indexer_id=candidate.indexer_id,
        published_at=candidate.published_at,
        title_id=ctx.unit.title_id,
    ):
        return True
    if too_many_untold(conn, candidate) or name_key(candidate.name) in ctx.refused:
        return True
    if (candidate.indexer_id, candidate.guid) not in ctx.chosen:
        if _is_shut(ctx, candidate, bad):
            return True
        sizes = bad.others.get(release_key(candidate.name, with_year=True)) if bad.others else None
        # Without a group many releases have the one name.
        if sizes is not None and (
            candidate.parsed.release_group or _is_near(candidate.size_bytes, sizes)
        ):
            return True
        if candidate.parsed.release_group and _is_repost(ctx, candidate, bad):
            return True
    if not bad.broken or not candidate.parsed.release_group:
        return False
    return _is_near(candidate.size_bytes, bad.broken.get(release_key(candidate.name), ()))


def _is_repost(ctx: TitleContext, candidate: Candidate, bad: BadUploads) -> bool:
    """Whether *candidate* is one of *bad.dropped* under another name, "-xpost" and the like. One
    posted since is a new upload, which may well be whole. An older one is tried after
    ``TRY_AGAIN``, as it may be the only copy left: its own failure blocks it, so once at most.
    One of a release a person turned down is what they did not want, whenever posted."""
    key = release_key(candidate.name, with_year=True)
    if key in bad.refused:
        return True
    if candidate.published_at is None:
        return False
    posted = datetime.fromisoformat(candidate.published_at)
    there = []
    for size, made in bad.dropped.get(key, ()):
        at = datetime.fromisoformat(made)
        lapsed = ctx.read_at is not None and ctx.read_at - at >= TRY_AGAIN
        if posted <= at and not lapsed:
            there.append(size)
    return _is_near(candidate.size_bytes, there)


def _is_near(size: int | None, sizes: Iterable[int]) -> bool:
    return bool(size) and any(is_same_upload(size or 0, other) for other in sizes)


def _is_left(conn: sqlite3.Connection, grab: sqlite3.Row, reason: str) -> bool:
    """Whether this was one wrong copy too many for each episode of *grab*, so that none posted by
    now is taken for them: a search would bring nothing."""
    if grab["kind"] == "movie" or not reason.startswith(_ANOTHERS):
        return False
    return state.grab_slots(conn, grab["id"]) <= _shut(conn, grab["title_id"]).keys()


def _is_shut(ctx: TitleContext, candidate: Candidate, bad: BadUploads) -> bool:
    """Whether *candidate* was posted too early for what it brings (``_shut``): each episode of it
    that has no file, or one that counts as none; or for a pack of its season (``_shut_packs``)."""
    held, posted = candidate.episode_ids, candidate.published_at

    def too_early(until: Iterable[str]) -> bool:
        times = [datetime.fromisoformat(at) for at in until]
        return bool(times) and (posted is None or datetime.fromisoformat(posted) <= min(times))

    if bad.packs and _is_pack(candidate.parsed):
        seasons = {e.season for e in ctx.episodes if e.id in held}
        if any(too_early([bad.packs[s]]) for s in seasons if s in bad.packs):
            return True
    # An episode with a file that counts says nothing where the release brings one without.
    lacking = [e for e in held if e not in ctx.standings]
    if any(e not in bad.shut for e in lacking):
        return False
    return too_early(bad.shut[e] for e in lacking or held if e in bad.shut)


def why_blocked(
    conn: sqlite3.Connection, ctx: TitleContext, candidate: Candidate, bad: BadUploads
) -> str:
    """Why ``is_blocked`` holds *candidate*, in words for a person."""
    # Imported here: the grabber leads back to this module.
    from mediaman.domain.engine.grab.grabber import GONE, SUSPECT

    said = set(
        state.block_reasons(
            conn,
            ctx.unit.kind,
            candidate.name,
            guid=candidate.guid,
            indexer_id=candidate.indexer_id,
            published_at=candidate.published_at,
            title_id=ctx.unit.title_id,
        )
    )
    if (
        name_key(candidate.name) in ctx.refused
        or not said.isdisjoint(_BY_A_PERSON)
        or (
            candidate.parsed.release_group
            and release_key(candidate.name, with_year=True) in bad.refused
        )
    ):
        return "a person asked for another copy in its place"
    if said & {GONE, SUSPECT}:
        return "the indexer no longer had it"
    if SET_ASIDE in said:
        return "the news server had nothing of it"
    if SKIPPED in said:
        return "the download program skipped it as one it had before"
    if any(map(cannot_tell, said)):
        return "its files did not say which episode each one is"
    if not said and too_many_untold(conn, candidate):
        return "other packs of the season did not say which episode each file is"
    if any(reason.startswith(_ANOTHERS) for reason in said):
        return "a download of it was of another show, or may have been"
    return "a download of it failed before"


def blocked_for_its_names(
    conn: sqlite3.Connection, ctx: TitleContext, candidate: Candidate
) -> bool:
    """Whether an entry of the blocklist, whichever title it was made for, keeps *candidate* from
    this one as its videos' names say no episode."""
    reasons = state.block_reasons(
        conn,
        ctx.unit.kind,
        candidate.name,
        guid=candidate.guid,
        indexer_id=candidate.indexer_id,
        published_at=candidate.published_at,
        title_id=ctx.unit.title_id,
    )
    return any(map(cannot_tell, reasons))


def too_many_untold(conn: sqlite3.Connection, candidate: Candidate) -> bool:
    """Whether *candidate* is a pack no more of which are taken (``PACKS_UNTOLD``)."""
    return candidate.season_pack and _packs_untold(conn, candidate.episode_ids) >= PACKS_UNTOLD


def _packs_untold(conn: sqlite3.Connection, episode_ids: tuple[int, ...]) -> int:
    """How many downloads of any of these episodes failed as nobody could tell their videos."""
    marks = ", ".join("?" for _ in episode_ids)
    like = " OR ".join("g.last_error LIKE ?" for _ in CANNOT_TELL)
    row = conn.execute(
        "SELECT COUNT(DISTINCT g.id) FROM engine_grabs g JOIN engine_grab_items i"
        f" ON i.grab_id = g.id WHERE g.state = 'failed' AND ({like}) AND i.episode_id IN ({marks})",
        (*CANNOT_TELL, *episode_ids),
    ).fetchone()
    return int(row[0])


def are_independent(kind: str, one: tuple[str, int], other: tuple[str, int]) -> bool:
    """Whether two videos, each its release and size, were made apart, so that one can vouch for the
    other: by two groups, and no file of one posted anew under the other's name, which has the very
    same size. Where one names no group its size has to be clearly another."""
    (name, size), (others, theirs) = one, other
    groups = [parse_release(n, kind).release_group for n in (name, others)]  # type: ignore[arg-type]
    if groups[0] and groups[1]:
        return size != theirs and groups[0].casefold() != groups[1].casefold()
    return release_key(name) != release_key(others) and not is_same_upload(size, theirs)


def lacked_by_packs(conn: sqlite3.Connection, episode_id: int) -> bool:
    """Whether enough packs came without the episode (``PACKS_UNTOLD``) that no more are fetched
    for it."""
    rows = conn.execute(
        "SELECT g.release_title FROM engine_grabs g JOIN engine_grab_items i ON i.grab_id = g.id"
        " JOIN engine_episodes e ON e.id = i.episode_id WHERE e.id = ? AND e.file_id IS NULL"
        " AND (g.state = 'imported' OR g.state = 'failed' AND g.last_error LIKE ?)",
        (episode_id, f"{NOTHING_TO_IMPORT}%"),
    )
    packs = [r for r in rows if _is_pack(parse_release(r[0], "tv"))]
    return len(packs) >= PACKS_UNTOLD


def is_same_upload(size: int, other: int) -> bool:
    """Whether two files are so much of a size that they may be one, whoever posted them."""
    return abs(size - other) <= _SAME_UPLOAD_SIZE * max(size, other)


def _given_up(conn: sqlite3.Connection, kind: str, title_id: int, season: int) -> bool:
    row = conn.execute(
        "SELECT 1 FROM engine_wanted_attempts a WHERE a.kind = ? AND a.title_id = ?"
        f" AND a.season_number = ? AND {state.GAVE_UP_SQL}",
        (kind, title_id, season),
    ).fetchone()
    return row is not None


def _next(conn: sqlite3.Connection, unit: Unit, now: str, next_release: NextRelease | None) -> None:
    if next_release is not None:
        try:
            next_release(unit)
            return
        except Exception:
            logger.exception("grabbing the next release after a failed download failed")
    try:
        enqueue(conn, unit, "retry", now)
    except Exception:
        # The planner searches the unit again on its own: nothing covers it any more.
        logger.exception("queueing a retry search after a failed download failed")


def _blocklist_entries(conn: sqlite3.Connection, grab: sqlite3.Row) -> list[dict[str, object]]:
    """The grab's release, with its posting time when a search kept it, and its twins: the same
    post as other indexers (or the same one under another guid) carry it."""
    rows = conn.execute(
        "SELECT DISTINCT c.guid, c.indexer_id, c.release_title, c.size_bytes, c.published_at"
        " FROM engine_release_candidates c JOIN engine_search_jobs j ON j.id = c.search_job_id"
        " WHERE j.kind = ? AND j.title_id = ?",
        (grab["kind"], grab["title_id"]),
    ).fetchall()
    own_key = (grab["indexer_id"], grab["guid"])
    published = next(
        (r["published_at"] for r in rows if (r["indexer_id"], r["guid"]) == own_key), None
    )
    own = {
        "release_title": grab["release_title"],
        "guid": grab["guid"],
        "indexer_id": grab["indexer_id"],
        "size_bytes": grab["size_bytes"],
        "published_at": published,
    }
    if published is None or grab["guid"] is None or grab["indexer_id"] is None:
        return [own]
    # A twin has the same name, and reading a name is what costs: only those are read.
    name = name_key(grab["release_title"])
    others = {
        (r["indexer_id"], r["guid"]): dict(r)
        for r in rows
        if r["indexer_id"] is not None
        and (r["indexer_id"], r["guid"]) != own_key
        and name_key(r["release_title"]) == name
    }
    kind = grab["kind"]
    merged = merge_twins([_candidate(own, kind), *(_candidate(o, kind) for o in others.values())])
    group = next(
        (m, *m.fallbacks)
        for m in merged
        if own_key in {(c.indexer_id, c.guid) for c in (m, *m.fallbacks)}
    )
    twins = [others[(c.indexer_id, c.guid)] for c in group if (c.indexer_id, c.guid) != own_key]
    return [own, *twins]


def _candidate(entry: dict[str, object], kind: str) -> Candidate:
    title = str(entry["release_title"])
    size = entry.get("size_bytes")
    return Candidate(
        item=NewznabItem(
            title=title,
            guid=str(entry["guid"]),
            link="",
            size=size if isinstance(size, int) else None,
            pubdate=None,
            indexer_id=int(entry["indexer_id"]),  # type: ignore[call-overload]
            categories=(),
            grabs=None,
            tvdbid=None,
            imdbid=None,
            tmdbid=None,
            tvmazeid=None,
        ),
        indexer_priority=0,
        parsed=parse_release(title, kind),  # type: ignore[arg-type]
        published_at=entry.get("published_at"),  # type: ignore[arg-type]
    )
