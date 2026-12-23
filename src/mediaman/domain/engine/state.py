"""The engine's state tables: searches, grabs, imports, blocklist, failures, scans.

Each write commits before it returns, so a caller can record its intent, then do
the outside effect (send to the client, delete a file) and never lose the record
to a crash. A write called while the connection already has a transaction open
raises OpenTransactionError: it would join that transaction and its record would
land only when the caller commits, after the outside effect. The schema has no CHECK on value lists, so this module is the one
place that validates them.

A change worth showing to a person (a download sent, imported, failed or cancelled, a title
that gave up) also writes a row of ``engine_events`` in the transaction of the change, so the
two never disagree. Readers are in ``live.events``.
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
import uuid
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any, NamedTuple

from mediaman.domain.eviction.removed import await_stopped
from mediaman.platform.db import write_transaction
from mediaman.shared.time import now_iso, parse_iso_utc

GRAB_ORIGINS = frozenset({"press", "rss", "upgrade", "backlog", "retry"})
SEARCH_REASONS = frozenset({"press", "new_episode", "cutoff", "backlog", "retry"})
#: Why a grab a person had another copy looked for was cancelled, and its release blocklisted.
TRIED_ANOTHER = "tried another release"
#: The same once a person has cleared what was said of the try for another copy.
_TRIED_ANOTHER_CLEARED = "tried another release, cleared"
#: How the reason starts of a release that turned out to be of another show of the same name. It
#: is blocked for the title it was fetched for alone: for the other show it is the right one.
OTHER_SHOW = "the download is of another show: "
#: The same where it may be.
MAYBE_OTHER_SHOW = "the download may be of another show: "
#: What follows it where nothing is said against the copy, but what is there is not to go for it.
FILE_STAYS = "the file there stays: "
#: What follows it where the file names a title, with that title.
NAMES = "its name says "
#: Why a download was stopped whose season's others, or release group's, were another show's.
LIKE_ANOTHERS = "too many downloads like it were of another show"
#: The most downloads of a film, or of an episode, kept for a person to say whether they are another
#: title's: each takes the room of a film.
MOST_IN_DOUBT = 3
_BLOCKS_SQL = (
    f"(title_id = ? OR (COALESCE(reason, '') NOT LIKE '{OTHER_SHOW}%'"
    f" AND COALESCE(reason, '') NOT LIKE '{MAYBE_OTHER_SHOW}%'))"
)
IMPORT_STEPS = ("planned", "transferring", "verified", "recorded", "old_removed", "done")
IMPORT_FAILED = "failed"
# 'sending' is a scan claimed by the sender; a new request then plans a fresh scan.
# A claim left by a crash goes back to 'planned'.
SCAN_TRANSITIONS: dict[str, frozenset[str]] = {
    "planned": frozenset({"sending", "failed"}),
    "sending": frozenset({"sent", "failed", "planned"}),
    "sent": frozenset(),
    "failed": frozenset(),
}
SCAN_STATES = frozenset(SCAN_TRANSITIONS)

# After a crash the client may already be further on than the row: a 'sending' grab
# can be found downloading or done, a 'queued' one done. 'held' is a failure of ours
# (disk full, permissions, a path mapping, an unmounted folder); it keeps the items
# and goes back to the state it can retry from.
GRAB_TRANSITIONS: dict[str, frozenset[str]] = {
    # A grab cancelled while sending is taken back out of the client by its sender.
    "sending": frozenset({"queued", "downloading", "completed", "failed", "held", "cancelled"}),
    "queued": frozenset({"downloading", "completed", "failed", "cancelled"}),
    "downloading": frozenset({"completed", "failed", "cancelled", "held"}),
    "completed": frozenset({"importing", "held", "cancelled"}),
    "importing": frozenset({"imported", "failed", "held"}),
    "held": frozenset({"sending", "downloading", "completed", "importing", "cancelled"}),
    "imported": frozenset(),
    "failed": frozenset(),
    "cancelled": frozenset(),
}
GRAB_STATES = frozenset(GRAB_TRANSITIONS)
# A grab in one of these states no longer holds its episodes or movie.
_FINISHED = frozenset({"imported", "failed", "cancelled"})
# Leaving 'sending' for one of these is the download client taking the grab.
_SENT = frozenset({"queued", "downloading", "completed"})

FAILURE_CAP = 8
_WRONG_SQL = f"(b.reason LIKE '{OTHER_SHOW}%' OR b.reason LIKE '{MAYBE_OTHER_SHOW}%')"
#: The downloads behind the title's entries b of the blocklist, with their episodes.
_BLOCKED_SQL = (
    " FROM engine_blocklist b"
    " JOIN engine_grabs g ON g.kind = b.kind AND g.title_id = b.title_id AND g.guid = b.guid"
    " JOIN engine_grab_items i ON i.grab_id = g.id JOIN engine_episodes e ON e.id = i.episode_id"
)
#: Of such an entry: only the length of the file there spoke against the copy, which says nothing
#: of whose that is.
_UNLIKE_THE_FILE_SQL = (
    f"(b.reason LIKE '{MAYBE_OTHER_SHOW}it runs % minutes, and the file there %'"
    f" OR b.reason LIKE '{MAYBE_OTHER_SHOW}it runs %, and the length of the file there%')"
)
#: From when a season's wrong copies count, in ``engine_meta``.
_COUNT_ANEW_SQL = (
    "INSERT INTO engine_meta (key, value) VALUES ('wrong_from:' || ? || ':' || ?, ?)"
    " ON CONFLICT (key) DO UPDATE SET value = excluded.value"
)
#: The failures counted for a row of ``engine_wanted_attempts`` named a that were none of the
#: season's: the download was another show's, or may be.
_ANOTHERS_SQL = (
    f"(SELECT COUNT(DISTINCT g.id){_BLOCKED_SQL}"
    f" WHERE a.kind = 'tv' AND b.kind = a.kind AND b.title_id = a.title_id AND {_WRONG_SQL}"
    " AND b.created_at > COALESCE(a.reset_at, '') AND e.season_number = a.season_number"
    # An upgrade is never counted, and one imported was no failure.
    " AND g.origin != 'upgrade' AND g.state != 'imported')"
)
#: Whether what such a row is of has given up, and not through those: without them its failures would
#: not have come to the cap.
GAVE_UP_SQL = (
    f"(a.gave_up_at IS NOT NULL AND a.failures - {_ANOTHERS_SQL} >= MIN(a.failures, {FAILURE_CAP}))"
)
BLOCKLIST_TIME_SLACK = timedelta(minutes=2)
_KINDS = frozenset({"movie", "tv"})
_GRAB_COLUMNS = frozenset(
    {
        "guid", "indexer_id", "client_id", "client_job_id", "size_bytes", "quality_source",
        "quality_resolution", "quality_modifier", "quality_name", "revision_version",
        "revision_real", "priority", "requested_by", "asked", "picked", "in_doubt",
        "unsure", "kept_file", "used",
    }
)  # fmt: skip


class GrabRefused(Exception):
    """An episode or movie of the grab already has an active grab."""


class OpenTransactionError(RuntimeError):
    """A write was called with a transaction open that it may not join, or without the one it
    lands in."""


@contextlib.contextmanager
def own_transaction(conn: sqlite3.Connection) -> Iterator[None]:
    """A write transaction that is committed when the block ends, never the caller's."""
    if conn.in_transaction:
        raise OpenTransactionError(
            "this write commits on its own before it returns; commit or roll back first"
        )
    with write_transaction(conn):
        yield


def _check(value: str, allowed: Iterable[str], what: str) -> str:
    if value not in allowed:
        raise ValueError(f"unknown {what}: {value!r}")
    return value


def _one(conn: sqlite3.Connection, sql: str, *params: Any) -> sqlite3.Row | None:
    row: sqlite3.Row | None = conn.execute(sql, params).fetchone()
    return row


# === Searches ===


def open_search_job(
    conn: sqlite3.Connection,
    kind: str,
    title_id: int,
    reason: str,
    now: str,
    *,
    season_number: int | None = None,
    priority: int = 0,
    requested_by: int | None = None,
) -> int:
    """Record that a search is starting and return its id."""
    _check(kind, _KINDS, "kind")
    _check(reason, SEARCH_REASONS, "search reason")
    with own_transaction(conn):
        cur = conn.execute(
            "INSERT INTO engine_search_jobs (kind, title_id, season_number, reason, priority,"
            " requested_by, created_at, started_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (kind, title_id, season_number, reason, priority, requested_by, now, now),
        )
    return int(cur.lastrowid or 0)


def finish_search_job(conn: sqlite3.Connection, job_id: int, outcome: str, now: str) -> None:
    with own_transaction(conn):
        conn.execute(
            "UPDATE engine_search_jobs SET finished_at = ?, outcome = ? WHERE id = ?",
            (now, outcome, job_id),
        )


def record_candidates(
    conn: sqlite3.Connection,
    job_id: int,
    candidates: Iterable[Mapping[str, Any]],
    expires_at: str,
) -> int:
    """Store the releases a search found; each is dropped after ``expires_at``."""
    rows = [
        (
            job_id,
            c["guid"],
            c.get("indexer_id"),
            c["release_title"],
            c.get("size_bytes"),
            c.get("published_at"),
            json.dumps(c["parsed"]) if c.get("parsed") is not None else None,
            c.get("rank"),
            c.get("rejection"),
            expires_at,
        )
        for c in candidates
    ]
    with own_transaction(conn):
        conn.executemany(
            "INSERT INTO engine_release_candidates (search_job_id, guid, indexer_id,"
            " release_title, size_bytes, published_at, parsed, rank, rejection, expires_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
    return len(rows)


def purge_expired_candidates(conn: sqlite3.Connection, now: str) -> int:
    with own_transaction(conn):
        cur = conn.execute("DELETE FROM engine_release_candidates WHERE expires_at <= ?", (now,))
    return cur.rowcount


# === Grabs ===


def begin_grab(
    conn: sqlite3.Connection,
    *,
    tracking_id: str,
    kind: str,
    title_id: int,
    release_title: str,
    origin: str,
    now: str,
    episode_ids: Iterable[int] = (),
    movie_id: int | None = None,
    first: Callable[[], None] | None = None,
    **columns: Any,
) -> int:
    """Write a grab in state ``sending`` with its active items, before it is sent.

    Raises GrabRefused when any episode or the movie already has an active grab;
    nothing is written then, nor when *first*, called under the same write lock, raises.
    """
    _check(kind, _KINDS, "kind")
    _check(origin, GRAB_ORIGINS, "grab origin")
    for name in columns:
        _check(name, _GRAB_COLUMNS, "grab column")
    episodes = list(episode_ids)
    if (kind == "movie") != (movie_id is not None) or (kind == "movie") == bool(episodes):
        raise ValueError("a movie grab needs a movie id and a tv grab needs episode ids")
    names = ["tracking_id", "kind", "title_id", "release_title", "origin", "state_since"]
    values = [tracking_id, kind, title_id, release_title, origin, now]
    names += ["created_at"]
    values += [now]
    names += ["updated_at", *columns]
    values += [now, *columns.values()]
    marks = ", ".join("?" * len(names))
    try:
        with own_transaction(conn):
            if first is not None:
                first()
            grab_id = int(
                conn.execute(
                    f"INSERT INTO engine_grabs ({', '.join(names)}) VALUES ({marks})", values
                ).lastrowid
                or 0
            )
            if movie_id is not None:
                conn.execute(
                    "INSERT INTO engine_grab_items (grab_id, movie_id) VALUES (?, ?)",
                    (grab_id, movie_id),
                )
            conn.executemany(
                "INSERT INTO engine_grab_items (grab_id, episode_id) VALUES (?, ?)",
                [(grab_id, e) for e in episodes],
            )
    except sqlite3.IntegrityError as exc:
        if "engine_grab_items" in str(exc):
            raise GrabRefused("an item of this grab already has an active grab") from exc
        raise
    return grab_id


def get_grab(conn: sqlite3.Connection, grab_id: int) -> sqlite3.Row | None:
    return _one(conn, "SELECT * FROM engine_grabs WHERE id = ?", grab_id)


def asked_of(conn: sqlite3.Connection, grab_id: int) -> frozenset[int]:
    """What a person asking about the download is after, as episode ids or the movie's: what of
    it had no file when it was sent and has none yet. Only when every one had a file, which
    makes it a swap, of all it has not brought yet."""
    rows = conn.execute(
        "SELECT COALESCE(i.episode_id, i.movie_id) AS item,"
        " COALESCE(ef.id, mf.id) IS NULL AS missing,"
        " COALESCE(ef.imported_from_grab_id, mf.imported_from_grab_id) IS g.id AS brought,"
        # A file that came after the download was sent does not make it a swap, but for one it
        # brought itself in place of another.
        " julianday(COALESCE(ef.added_at, mf.added_at)) > julianday(g.created_at)"
        " AND NOT EXISTS (SELECT 1 FROM engine_import_steps s WHERE s.grab_id = g.id"
        "  AND s.old_file_id IS NOT NULL"
        "  AND g.id IS COALESCE(ef.imported_from_grab_id, mf.imported_from_grab_id)"
        "  AND substr(s.target_path, -length(COALESCE(ef.relative_path, mf.relative_path)) - 1)"
        "   = '/' || COALESCE(ef.relative_path, mf.relative_path)) AS since"
        " FROM engine_grab_items i JOIN engine_grabs g ON g.id = i.grab_id"
        " LEFT JOIN engine_episodes e ON e.id = i.episode_id"
        " LEFT JOIN engine_episode_files ef ON ef.id = e.file_id"
        " LEFT JOIN engine_movies m ON m.id = i.movie_id"
        " LEFT JOIN engine_movie_files mf ON mf.id = m.file_id"
        " WHERE g.id = ?",
        (grab_id,),
    ).fetchall()
    swap = not any(r["missing"] or r["since"] for r in rows)
    return frozenset(r["item"] for r in rows if r["missing"] or (swap and not r["brought"]))


def asked_items(
    conn: sqlite3.Connection,
    kind: str,
    title_id: int,
    season: int | None,
    queued: str | None = None,
) -> frozenset[int]:
    """``asked_of`` the movie's, season's or (with no season) show's download that last failed
    or was turned down, when a person asked for it: having another copy fetched is asking. One
    kept for its video failed too. Empty otherwise, and where another was sent between it and
    *queued*, when a search was: that one follows the other."""
    # Imported here: the import writes through this module.
    from mediaman.domain.engine.importing.run import KEPT_SQL

    row = conn.execute(
        "SELECT g.id, g.asked OR g.state = 'cancelled' FROM engine_grabs g"
        " JOIN engine_grab_items i ON i.grab_id = g.id"
        " LEFT JOIN engine_episodes e ON e.id = i.episode_id"
        " WHERE g.kind = ? AND g.title_id = ?"
        f" AND (g.state = 'failed' OR {KEPT_SQL} OR (g.state = 'cancelled' AND g.last_error = ?))"
        " AND (? IS NULL OR e.season_number = ?)"
        " ORDER BY g.state_since DESC, g.id DESC LIMIT 1",
        (kind, title_id, TRIED_ANOTHER, season, season),
    ).fetchone()
    if row is not None and queued is not None and _sent_between(conn, row[0], season, queued):
        row = None
    # What was stopped for others like it is still asked for until anything else is sent for it.
    stopped = conn.execute(
        "SELECT DISTINCT g.id FROM engine_grabs g JOIN engine_grab_items i ON i.grab_id = g.id"
        " JOIN engine_episodes e ON e.id = i.episode_id WHERE g.kind = ? AND g.title_id = ?"
        " AND g.state = 'cancelled' AND g.last_error = ? AND g.asked"
        " AND (? IS NULL OR e.season_number = ?) AND NOT EXISTS (SELECT 1"
        "  FROM engine_grab_items n WHERE n.episode_id = i.episode_id AND n.grab_id > g.id)",
        (kind, title_id, LIKE_ANOTHERS, season, season),
    ).fetchall()
    grabs = [*([row[0]] if row is not None and row[1] else []), *(r[0] for r in stopped)]
    return frozenset().union(*(asked_of(conn, grab_id) for grab_id in grabs))


def _sent_between(conn: sqlite3.Connection, grab_id: int, season: int | None, until: str) -> bool:
    """Whether another download of the title, of *season* where one is given, was sent after the
    grab ended and before *until*."""
    row = conn.execute(
        "SELECT 1 FROM engine_grabs g JOIN engine_grabs n ON n.kind = g.kind"
        " AND n.title_id = g.title_id AND n.id > g.id"
        " JOIN engine_grab_items i ON i.grab_id = n.id"
        " LEFT JOIN engine_episodes e ON e.id = i.episode_id"
        " WHERE g.id = ? AND (? IS NULL OR e.season_number = ?)"
        " AND julianday(n.created_at) > julianday(g.state_since)"
        " AND julianday(n.created_at) <= julianday(?) LIMIT 1",
        (grab_id, season, season, until),
    ).fetchone()
    return row is not None


def parts_since(
    conn: sqlite3.Connection, kind: str, title_id: int, items: Collection[int], since: str
) -> int:
    """How many copies a person asked for in place of the files of *items* (the movie or episodes
    of the title), sent since *since*, were only parts of it, or could not be placed."""
    # Imported here: these write through this module.
    from mediaman.domain.engine.failures import NOTHING_TO_IMPORT
    from mediaman.domain.engine.importing.run import KEPT_SQL

    marks = ", ".join("?" * len(items))
    row = conn.execute(
        "SELECT COUNT(DISTINCT g.id) FROM engine_grabs g"
        " JOIN engine_grab_items i ON i.grab_id = g.id"
        " WHERE g.kind = ? AND g.title_id = ? AND g.origin = 'upgrade' AND g.asked = 1"
        " AND julianday(g.created_at) >= julianday(?)"
        f" AND ({KEPT_SQL} OR {LET_GO_SQL} OR g.state = 'failed' AND g.last_error = ?)"
        f" AND COALESCE(i.episode_id, i.movie_id) IN ({marks})",
        (kind, title_id, since, NOTHING_TO_IMPORT, *items),
    ).fetchone()
    return int(row[0])


def another_copy_of(
    conn: sqlite3.Connection, kind: str, title_id: int, chosen: Iterable[int]
) -> frozenset[int]:
    """Those of *chosen* (episode ids, or the movie's) whose file any other copy may take the
    place of: a person had a download of it dropped for another copy, and nothing of it was
    imported or picked by them since. One they picked stands for itself alone, as it may be the
    copy in one language."""
    # Imported here: the grabber writes through this module.
    from mediaman.domain.engine.grab.grabber import PRESS_PRIORITY

    decided: dict[int, bool] = {}
    for row in conn.execute(
        "SELECT COALESCE(i.episode_id, i.movie_id) AS item,"
        " g.state = 'cancelled' AND COALESCE(g.last_error, '') LIKE ? AS dropped"
        " FROM engine_grabs g JOIN engine_grab_items i ON i.grab_id = g.id"
        " WHERE g.kind = ? AND g.title_id = ? AND (g.state = 'imported' OR g.priority = ?"
        "  OR g.state = 'cancelled' AND COALESCE(g.last_error, '') LIKE ?)"
        " ORDER BY g.id DESC",
        (f"{TRIED_ANOTHER}%", kind, title_id, PRESS_PRIORITY, f"{TRIED_ANOTHER}%"),
    ):
        decided.setdefault(row["item"], bool(row["dropped"]))
    return frozenset(item for item in chosen if decided.get(item))


def given_up_items(conn: sqlite3.Connection, kind: str, title_id: int) -> frozenset[int]:
    """The episodes (or the movie) of the title's seasons that gave up: no other copy a person
    asked for is grabbed in their place, not even as part of a pack that also holds a season still
    being tried."""
    if kind == "movie":
        what = "SELECT title_id FROM engine_wanted_attempts a WHERE"
    else:
        what = (
            "SELECT e.id FROM engine_wanted_attempts a JOIN engine_episodes e"
            " ON e.series_id = a.title_id AND e.season_number = a.season_number WHERE"
        )
    rows = conn.execute(f"{what} a.kind = ? AND a.title_id = ? AND {GAVE_UP_SQL}", (kind, title_id))
    return frozenset(row[0] for row in rows)


def imported_since(
    conn: sqlite3.Connection, kind: str, title_id: int, since: str
) -> frozenset[int]:
    """The title's episodes (or the movie) a download of which was imported after *since*."""
    rows = conn.execute(
        "SELECT COALESCE(i.episode_id, i.movie_id) FROM engine_grabs g"
        " JOIN engine_grab_items i ON i.grab_id = g.id WHERE g.kind = ? AND g.title_id = ?"
        " AND g.state = 'imported' AND g.state_since > ?",
        (kind, title_id, since),
    ).fetchall()
    return frozenset(row[0] for row in rows)


def set_grab_state(
    conn: sqlite3.Connection,
    grab_id: int,
    new_state: str,
    now: str,
    *,
    error: str | None = None,
    our_fault: bool | None = None,
    client_job_id: str | None = None,
    held_as: str | None = None,
) -> None:
    """Move a grab along an allowed transition; leaving the active states frees its items.
    Reaching ``imported`` forgets the failures of each season or movie it was for. With *held_as*
    only one still held for that very reason is moved: ValueError for another, as for a
    transition that is not allowed."""
    _check(new_state, GRAB_STATES, "grab state")
    if new_state in _FINISHED:
        _measure_its_files(conn, grab_id)
    with own_transaction(conn):
        row = _one(conn, "SELECT state, last_error FROM engine_grabs WHERE id = ?", grab_id)
        if row is None:
            raise LookupError(f"no grab {grab_id}")
        if held_as is not None and (row["state"], row["last_error"]) != ("held", held_as):
            raise ValueError(f"grab {grab_id} is no longer held for {held_as}")
        if new_state not in GRAB_TRANSITIONS[row["state"]]:
            raise ValueError(f"a grab cannot go from {row['state']} to {new_state}")
        conn.execute(
            "UPDATE engine_grabs SET state = ?, state_since = ?, updated_at = ?,"
            " last_error = COALESCE(?, last_error), our_fault = COALESCE(?, our_fault),"
            " client_job_id = COALESCE(?, client_job_id),"
            # What held it may take days: a wait after that is one of its own.
            " doubted_since = CASE WHEN ? THEN NULL ELSE doubted_since END WHERE id = ?",
            (
                new_state,
                now,
                now,
                error,
                None if our_fault is None else int(our_fault),
                client_job_id,
                new_state == "held",
                grab_id,
            ),
        )
        if new_state in _FINISHED:
            conn.execute("UPDATE engine_grab_items SET active = 0 WHERE grab_id = ?", (grab_id,))
            _await_its_files(conn, grab_id)
        if new_state == "imported":
            for kind, title_id, season in grab_units(conn, grab_id):
                conn.execute(RESET_ATTEMPTS_SQL, (kind, title_id, season, now))
        if new_state in _FINISHED:
            _grab_event(conn, new_state, grab_id, now)
        elif row["state"] == "sending" and new_state in _SENT:
            _grab_event(conn, "grabbed", grab_id, now)


def set_grab_source(
    conn: sqlite3.Connection,
    grab_id: int,
    *,
    guid: str,
    indexer_id: int,
    release_title: str,
    now: str,
) -> None:
    """Name the copy of the release the grab's NZB came from, so a later blocklist entry or
    failure points at the indexer that served it."""
    with own_transaction(conn):
        conn.execute(
            "UPDATE engine_grabs SET guid = ?, indexer_id = ?, release_title = ?, updated_at = ?"
            " WHERE id = ?",
            (guid, indexer_id, release_title, now, grab_id),
        )


def fail_sending_grab(
    conn: sqlite3.Connection, grab_id: int, now: str, *, error: str, our_fault: bool
) -> bool:
    """Fail the grab and free its items only while it is still ``sending``; False when it
    had moved on, as when the client was found to have it."""
    with own_transaction(conn):
        moved = conn.execute(
            "UPDATE engine_grabs SET state = 'failed', state_since = ?, updated_at = ?,"
            " last_error = ?, our_fault = ? WHERE id = ? AND state = 'sending'",
            (now, now, error, int(our_fault), grab_id),
        ).rowcount
        if moved:
            conn.execute("UPDATE engine_grab_items SET active = 0 WHERE grab_id = ?", (grab_id,))
            _grab_event(conn, "failed", grab_id, now)
    return bool(moved)


# A person's word that a kept download is the title's no longer holds: they are asked again.
_UNSAID = "picked = CASE WHEN used THEN 0 ELSE picked END, used = 0"


def use_kept(
    conn: sqlite3.Connection,
    grab_id: int,
    now: str,
    *,
    why: str,
    replace: Collection[int],
    short: bool = False,
) -> bool:
    """A person said that this download kept in doubt is the title's, told that it takes the place of
    the files *replace*: it waits with *why* to be imported, which *short* says there is no room
    for yet, and holds again what no other download is for. False when it is no longer kept."""
    from mediaman.domain.engine.importing.run import KEPT_SQL

    with own_transaction(conn):
        moved = conn.execute(
            "UPDATE engine_grabs AS g SET last_error = ?, state_since = ?, updated_at = ?,"
            # Room is made for it as for any a person picked, and a wait it had before is over.
            " picked = 1, asked = 1, used = 1, unsure = 0, doubted_since = NULL,"
            " size_bytes = COALESCE(size_bytes, json_extract(kept_file, '$.bytes')),"
            " kept_file = json_set(COALESCE(kept_file, '{}'),"
            "  '$.held_as', last_error, '$.replaces', json(?), '$.short', json(?))"
            f" WHERE g.id = ? AND g.in_doubt = 1 AND {KEPT_SQL}",
            (why, now, now, json.dumps(sorted(replace)), json.dumps(short), grab_id),
        ).rowcount
        if moved:
            conn.execute(
                "UPDATE engine_grab_items AS i SET active = 1 WHERE grab_id = ?"
                " AND NOT EXISTS (SELECT 1 FROM engine_grab_items j WHERE j.active = 1"
                "  AND (j.episode_id = i.episode_id OR j.movie_id = i.movie_id))",
                (grab_id,),
            )
    return bool(moved)


def hand_over(
    conn: sqlite3.Connection,
    grab_id: int,
    series_id: int,
    episode_ids: Collection[int],
    now: str,
    *,
    why: str,
) -> bool:
    """Keep a download kept in doubt for these episodes of the show *series_id* instead, as it is
    of that one; *why* is what is asked of it there until a person says that it is used. For the
    show it was fetched for it is over as one let go, and still counts as a wrong copy of its
    season. False when it is no longer kept."""
    from mediaman.domain.engine.importing.run import KEPT_SQL

    with own_transaction(conn):
        was = _one(conn, "SELECT * FROM engine_grabs WHERE id = ?", grab_id)
        moved = conn.execute(
            "UPDATE engine_grabs AS g SET title_id = ?, last_error = ?, updated_at = ?"
            f" WHERE g.id = ? AND g.kind = 'tv' AND g.in_doubt = 1 AND {KEPT_SQL}",
            (series_id, why, now, grab_id),
        ).rowcount
        if moved and was is not None:
            left = {name: was[name] for name in was.keys() if name != "id"} | {  # noqa: SIM118
                "tracking_id": uuid.uuid4().hex, "client_job_id": None, "kept_file": None,
                "state": "cancelled", "state_since": now, "updated_at": now, "our_fault": 0,
                "last_error": "it went to the show it is of",
            }  # fmt: skip
            marks = ", ".join("?" for _ in left)
            stays = conn.execute(
                f"INSERT INTO engine_grabs ({', '.join(left)}) VALUES ({marks})",  # nosec B608
                tuple(left.values()),
            ).lastrowid
            conn.execute(
                "UPDATE engine_grab_items SET grab_id = ?, active = 0 WHERE grab_id = ?",
                (stays, grab_id),
            )
            conn.executemany(
                "INSERT INTO engine_grab_items (grab_id, episode_id, active) VALUES (?, ?, 0)",
                [(grab_id, episode_id) for episode_id in episode_ids],
            )
    return bool(moved)


def ask_again(conn: sqlite3.Connection, grab_id: int, now: str) -> None:
    """Keep again, as it was kept, a download a person said is the title's: what they said it of has
    changed."""
    with own_transaction(conn):
        conn.execute(
            "UPDATE engine_grabs SET state = 'held', state_since = ?, updated_at = ?, our_fault = 1,"
            f" last_error = json_extract(kept_file, '$.held_as'), {_UNSAID}"
            " WHERE id = ? AND used AND state = 'importing'",
            (now, now, grab_id),
        )
        conn.execute("UPDATE engine_grab_items SET active = 0 WHERE grab_id = ?", (grab_id,))
        # A plan not begun names the file there was then: the next yes plans anew.
        conn.execute(
            "UPDATE engine_import_steps SET step = ?, updated_at = ?"
            " WHERE grab_id = ? AND step = 'planned' AND target_path IS NOT NULL",
            (IMPORT_FAILED, now, grab_id),
        )


#: Set in a held grab's ``kept_file`` once a person has stopped or switched off what it is for.
ASK_OVER = "$.ask_over"


def end_asks(conn: sqlite3.Connection, items_sql: str, params: Iterable[object]) -> None:
    """A person stopped or switched off the items of ``engine_grab_items`` that *items_sql*
    picks: what they had asked for of them is over. Lands with the caller's change, so only
    inside its transaction."""
    if not conn.in_transaction:
        raise OpenTransactionError("end the ask inside the transaction of the change that ends it")
    conn.execute(
        "UPDATE engine_grabs SET kept_file = json_set(COALESCE(kept_file, '{}'), ?, 1)"  # nosec B608
        " WHERE state = 'held' AND id IN"
        f" (SELECT grab_id FROM engine_grab_items WHERE {items_sql})",
        (ASK_OVER, *params),
    )


def take_up(conn: sqlite3.Connection, grab_id: int, now: str) -> bool:
    """Begin the import of a download held for a person anew, unless another for any of the same is
    on its way or they have said something of it: False then. ``put_back`` undoes it."""
    from mediaman.domain.engine.importing.run import KEPT_SQL

    with own_transaction(conn):
        moved = conn.execute(
            "UPDATE engine_grabs AS g SET state = 'importing', state_since = ?, updated_at = ?"
            f" WHERE g.id = ? AND g.used = 0 AND {KEPT_SQL} AND NOT EXISTS ("
            "SELECT 1 FROM engine_grab_items i JOIN engine_grab_items j ON j.active = 1"
            " AND (j.episode_id = i.episode_id OR j.movie_id = i.movie_id) WHERE i.grab_id = g.id)",
            (now, now, grab_id),
        ).rowcount
        if moved:
            conn.execute("UPDATE engine_grab_items SET active = 1 WHERE grab_id = ?", (grab_id,))
    return bool(moved)


def put_back(
    conn: sqlite3.Connection,
    grab_id: int,
    *,
    looked: str | None = None,
    says: tuple[str, bool, str | None] | None = None,
) -> None:
    """Hold again for a person a download ``take_up`` began to import. *looked* is what
    ``marked_for`` said as it was judged, and *says* why it is held now, whether they are asked of
    it, and its ``kept_file``."""
    why, asks, kept = says or (None, None, None)
    # What an earlier look kept and this one does not say goes.
    patch = {"by_length": None, **json.loads(kept)} if kept else {}
    if looked is not None:
        patch["looked"] = looked
    with own_transaction(conn):
        conn.execute(
            "UPDATE engine_grabs SET state = 'held', last_error = COALESCE(?, last_error),"
            " in_doubt = COALESCE(?, in_doubt),"
            " kept_file = json_patch(COALESCE(kept_file, '{}'), ?)"
            " WHERE id = ? AND state = 'importing'",
            (why, asks, json.dumps(patch), grab_id),
        )
        conn.execute("UPDATE engine_grab_items SET active = 0 WHERE grab_id = ?", (grab_id,))


#: Of a grab g: the files of what it is for that a person has replaced as they are wrong.
_MARKED_FOR_SQL = (
    "(SELECT GROUP_CONCAT(file) FROM (SELECT DISTINCT COALESCE(e.file_id, m.file_id) AS file"
    " FROM engine_grab_items i LEFT JOIN engine_episodes e ON e.id = i.episode_id"
    " LEFT JOIN engine_movies m ON m.id = i.movie_id WHERE i.grab_id = g.id AND ("
    "e.file_id IN (SELECT id FROM engine_episode_files WHERE other_show_state IN ('asked', 'again'))"
    " OR m.file_id IN (SELECT id FROM engine_movie_files WHERE other_show_state IN ('asked', 'again')))"
    " ORDER BY file))"
)


def marked_for(conn: sqlite3.Connection, grab_id: int) -> str:
    """The files of what the grab is for that a person has replaced as they are wrong; "" for none."""
    row = _one(conn, f"SELECT {_MARKED_FOR_SQL} FROM engine_grabs g WHERE g.id = ?", grab_id)
    return "" if row is None or row[0] is None else str(row[0])


def to_look_at_again(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """The downloads held for a person, oldest first, that were not looked at since the files there
    were marked for replacement; one at a time for each film or episode."""
    from mediaman.domain.engine.importing.run import KEPT_SQL, WAITS_FOR_A_FIX_SQL

    rows = conn.execute(
        f"SELECT g.*, {_MARKED_FOR_SQL} AS marked FROM engine_grabs g"
        f" WHERE {KEPT_SQL} AND g.used = 0 AND {WAITS_FOR_A_FIX_SQL} ORDER BY g.id"
    ).fetchall()
    found, taken = [], set[int]()
    for row in rows:
        if row["marked"] and row["marked"] != json.loads(row["kept_file"] or "{}").get("looked"):
            slots = grab_slots(conn, row["id"])
            if taken.isdisjoint(slots):
                found.append(row)
                taken |= slots
    return found


def waiting_for_a_person(conn: sqlite3.Connection) -> tuple[set[int], set[int]]:
    """The episodes, and the films, of which a copy is held that a person is asked about: no other
    is fetched by itself."""
    from mediaman.domain.engine.importing.run import KEPT_SQL, WAITS_FOR_A_FIX_SQL

    rows = conn.execute(
        "SELECT i.episode_id, i.movie_id FROM engine_grabs g JOIN engine_grab_items i"
        f" ON i.grab_id = g.id WHERE g.in_doubt = 1 AND {KEPT_SQL} AND {WAITS_FOR_A_FIX_SQL}"
    ).fetchall()
    return {r[0] for r in rows if r[0] is not None}, {r[1] for r in rows if r[1] is not None}


def was_just_stopped(
    conn: sqlite3.Connection, kind: str, title_id: int, release: str, now: datetime
) -> bool:
    """Whether a download of *release* for the title was stopped within the last day as others like
    it were another show's."""
    return (
        _one(
            conn,
            "SELECT 1 FROM engine_grabs WHERE kind = ? AND title_id = ? AND state = 'cancelled'"
            " AND last_error = ? AND release_title = ? COLLATE NOCASE AND state_since > ?",
            kind,
            title_id,
            LIKE_ANOTHERS,
            release,
            (now - timedelta(days=1)).isoformat(),
        )
        is not None
    )


def hold_failed_grab(
    conn: sqlite3.Connection,
    grab_id: int,
    now: str,
    *,
    error: str,
    in_doubt: bool = False,
    kept_file: str | None = None,
) -> bool:
    """Hold, as a fault of ours, a grab failed for its release that left a video a person should
    see. Its episodes or movie stay free for another release, and it keeps no size, as nothing of
    it is still to arrive: no version of mediaman then makes room for it. *in_doubt* says it is
    kept as it may be another title's, and *kept_file* what of it a person could use. False when
    the grab is not a failed release."""
    with own_transaction(conn):
        return (
            conn.execute(
                "UPDATE engine_grabs SET state = 'held', state_since = ?, updated_at = ?,"
                " last_error = ?, our_fault = 1, size_bytes = NULL, in_doubt = ?,"
                f" kept_file = COALESCE(?, kept_file), {_UNSAID}"
                " WHERE id = ? AND state = 'failed' AND our_fault = 0",
                (now, now, error, int(in_doubt), kept_file, grab_id),
            ).rowcount
            > 0
        )


def name_kept_file(conn: sqlite3.Connection, grab_id: int, kept_file: str) -> None:
    """Note *kept_file* of a download held in doubt since before that was kept."""
    with own_transaction(conn):
        conn.execute(
            "UPDATE engine_grabs SET kept_file = json_patch(COALESCE(kept_file, '{}'), ?)"
            " WHERE id = ? AND state = 'held' AND in_doubt = 1",
            (kept_file, grab_id),
        )


#: Of a row of ``engine_grabs``: only the runtime that is listed speaks against what is kept of it.
BY_LENGTH_SQL = "json_extract(kept_file, '$.by_length') IS NOT NULL"


def kept_in_doubt(
    conn: sqlite3.Connection, kind: str, title_id: int, slots: Collection[int] | None = None
) -> list[sqlite3.Row]:
    """The downloads of the title kept as they may be another title's, newest first; with *slots*,
    those for nothing but these episodes, or this movie."""
    rows = conn.execute(
        "SELECT * FROM engine_grabs WHERE kind = ? AND title_id = ? AND state = 'held'"
        f" AND in_doubt = 1 AND NOT {BY_LENGTH_SQL} ORDER BY id DESC",
        (kind, title_id),
    ).fetchall()
    if slots is None:
        return rows
    return [row for row in rows if grab_slots(conn, row["id"]) <= set(slots)]


def in_doubt_by_slot(conn: sqlite3.Connection, kind: str, title_id: int) -> Counter[int]:
    """How many downloads of each episode of the title, or of the movie, are kept in doubt, or
    were until they were removed for being nobody's to look at, since one was last imported."""
    rows = conn.execute(
        "SELECT COALESCE(i.episode_id, i.movie_id) FROM engine_grabs g"
        " JOIN engine_grab_items i ON i.grab_id = g.id"
        f" WHERE g.kind = ? AND g.title_id = ? AND g.in_doubt = 1 AND NOT {BY_LENGTH_SQL}"
        " AND (g.state = 'held'"
        "  OR g.state = 'failed' AND NOT EXISTS (SELECT 1 FROM engine_grab_items j"
        "   JOIN engine_grabs n ON n.id = j.grab_id WHERE n.id > g.id AND n.state = 'imported'"
        "   AND (j.episode_id = i.episode_id OR j.movie_id = i.movie_id)))",
        (kind, title_id),
    )
    return Counter(slot for (slot,) in rows)


def grab_slots(conn: sqlite3.Connection, grab_id: int) -> set[int]:
    """The episodes, or the movie, that a grab is for."""
    return {
        row[0]
        for row in conn.execute(
            "SELECT COALESCE(episode_id, movie_id) FROM engine_grab_items WHERE grab_id = ?",
            (grab_id,),
        )
    }


#: A row of ``engine_grabs`` named g, once kept in doubt and let go: a try that brought nothing.
LET_GO_SQL = "(g.state = 'cancelled' AND g.in_doubt = 1)"


def drop_in_doubt(conn: sqlite3.Connection, grab_id: int, now: str) -> None:
    """Let go a download kept in doubt that nobody needs any more; the watcher removes its folder."""
    with contextlib.suppress(ValueError):  # a person let it go meanwhile
        set_grab_state(conn, grab_id, "cancelled", now, error="no longer needed")


def release_kept(conn: sqlite3.Connection, grab_id: int, now: str) -> None:
    """A grab held for its video, once that is removed: failed for its release again, from when
    it was held, so that it still counts as a copy that could not be used."""
    # Imported here: these write through this module.
    from mediaman.domain.engine.failures import NOTHING_TO_IMPORT
    from mediaman.domain.engine.importing.run import KEPT_SQL

    with own_transaction(conn):
        conn.execute(
            "UPDATE engine_grabs AS g SET state = 'failed', our_fault = 0, last_error = ?,"
            f" updated_at = ? WHERE g.id = ? AND {KEPT_SQL}",
            (NOTHING_TO_IMPORT, now, grab_id),
        )
        _await_its_files(conn, grab_id)


def replaced_by(conn: sqlite3.Connection, grab_id: int) -> str | None:
    """How a failed grab was replaced: ``imported`` where a later one brought any of what it was
    for, ``active`` where another is still to bring some of it, None where neither did."""
    row = _one(
        conn,
        "SELECT MAX(g.id > i.grab_id AND g.state = 'imported'), MAX(o.active)"
        " FROM engine_grab_items i JOIN engine_grab_items o"
        " ON o.episode_id = i.episode_id OR o.movie_id = i.movie_id"
        " JOIN engine_grabs g ON g.id = o.grab_id WHERE i.grab_id = ? AND g.id != i.grab_id",
        grab_id,
    )
    if row is None:
        return None
    return "imported" if row[0] else "active" if row[1] else None


def take_back_grab(conn: sqlite3.Connection, grab_id: int, now: str, *, client_job_id: str) -> bool:
    """Follow again a failed grab whose job the client turned out to have. False, with nothing
    written, when another grab holds or has since brought any of what it was for."""
    with own_transaction(conn):
        if replaced_by(conn, grab_id) or not grab_units(conn, grab_id):
            return False
        moved = conn.execute(
            "UPDATE engine_grabs SET state = 'queued', state_since = ?, updated_at = ?,"
            " last_error = NULL, our_fault = 0, client_job_id = ?"
            " WHERE id = ? AND state = 'failed'",
            (now, now, client_job_id, grab_id),
        ).rowcount
        if moved:
            conn.execute("UPDATE engine_grab_items SET active = 1 WHERE grab_id = ?", (grab_id,))
            _grab_event(conn, "grabbed", grab_id, now)
    return bool(moved)


def fail_release(
    conn: sqlite3.Connection,
    grab_id: int,
    now: str,
    *,
    error: str,
    blocklist: Iterable[Mapping[str, Any]] = (),
    ours: bool = False,
    keep: bool = False,
) -> list[int] | None:
    """Fail the grab for its release's fault, blocklist *blocklist* and count one failure for
    each season (-1 for a movie) the grab was for, all in one transaction. With *ours* the
    fault is ours and no failure is counted. With *keep* the grab is held rather than failed, as
    ``hold_failed_grab`` leaves one, for the videos in its folder.

    Each entry of *blocklist* holds ``release_title`` and may hold ``guid``, ``indexer_id``,
    ``published_at`` and ``size_bytes``; one whose guid is listed already is skipped. A
    replacement (origin ``upgrade``) is not counted. Returns the seasons whose count reached
    the cap on this call; None, with nothing written, when the grab cannot fail from where it
    is (it finished, or waits to be imported), so a second report is never counted twice.
    """
    _measure_its_files(conn, grab_id)
    with own_transaction(conn):
        row = _one(conn, "SELECT * FROM engine_grabs WHERE id = ?", grab_id)
        if row is None or "failed" not in GRAB_TRANSITIONS[row["state"]]:
            return None
        conn.execute(
            "UPDATE engine_grabs SET state = ?, state_since = ?, updated_at = ?, last_error = ?,"
            " our_fault = ?, size_bytes = CASE WHEN ? THEN NULL ELSE size_bytes END WHERE id = ?",
            ("held" if keep else "failed", now, now, error, int(ours or keep), keep, grab_id),
        )
        if not keep:
            _await_its_files(conn, grab_id)
        units = grab_units(conn, grab_id)
        conn.execute("UPDATE engine_grab_items SET active = 0 WHERE grab_id = ?", (grab_id,))
        _grab_event(conn, "failed", grab_id, now)
        for entry in blocklist:
            guid = entry.get("guid")
            if guid is not None and _one(
                conn,
                f"SELECT 1 FROM engine_blocklist WHERE kind = ? AND guid = ? AND {_BLOCKS_SQL} LIMIT 1",
                row["kind"],
                guid,
                row["title_id"],
            ):
                continue
            conn.execute(
                "INSERT INTO engine_blocklist (kind, title_id, release_title, guid, indexer_id,"
                " published_at, size_bytes, reason, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    row["kind"],
                    row["title_id"],
                    entry["release_title"],
                    guid,
                    entry.get("indexer_id"),
                    entry.get("published_at"),
                    entry.get("size_bytes"),
                    error,
                    now,
                ),
            )
        if ours or row["origin"] == "upgrade":
            return []
        return [
            season
            for kind, title_id, season in units
            if _count_failure(
                conn, kind, title_id, season, now, None, grab_id=grab_id, reason=error
            )
        ]


def _measure_its_files(conn: sqlite3.Connection, grab_id: int) -> None:
    """See what a grab about to be over has on the disks, before the database is held for
    writing."""
    # Imported here: the evictor reads the engine.
    from mediaman.domain.eviction.run import measure_again

    ref = _one(conn, "SELECT tracking_id FROM engine_grabs WHERE id = ?", grab_id)
    if ref is not None and not conn.in_transaction:
        measure_again(conn, ref[0])


def _await_its_files(conn: sqlite3.Connection, grab_id: int) -> None:
    """What a grab that is over has on the disks is waited for from that moment, so that no
    restart comes between."""
    ref = _one(conn, "SELECT tracking_id FROM engine_grabs WHERE id = ?", grab_id)
    if ref is not None:
        await_stopped(conn, ref[0])


def cancel_grab(conn: sqlite3.Connection, grab_id: int, now: str, *, error: str) -> bool:
    """Cancel a grab not yet downloaded (``sending``, ``queued`` or ``downloading``) and free its
    items, with no blocklist entry and no failure counted; False, with nothing written, from
    any other state."""
    _measure_its_files(conn, grab_id)
    with own_transaction(conn):
        moved = conn.execute(
            "UPDATE engine_grabs SET state = 'cancelled', state_since = ?, updated_at = ?,"
            " last_error = ? WHERE id = ? AND state IN ('sending', 'queued', 'downloading')",
            (now, now, error, grab_id),
        ).rowcount
        if moved:
            conn.execute("UPDATE engine_grab_items SET active = 0 WHERE grab_id = ?", (grab_id,))
            _grab_event(conn, "cancelled", grab_id, now)
            _await_its_files(conn, grab_id)
    return bool(moved)


def clear_replacements_asked_again(conn: sqlite3.Connection, kind: str, tmdb_id: int) -> bool:
    """Stop listing the title's replacements that had another copy looked for; False where none
    was listed."""
    table = "engine_movies" if kind == "movie" else "engine_series"
    with own_transaction(conn):
        cleared = conn.execute(
            "UPDATE engine_grabs SET last_error = ? WHERE kind = ? AND state = 'cancelled'"  # nosec B608
            " AND origin = 'upgrade' AND last_error = ?"
            f" AND title_id IN (SELECT id FROM {table} WHERE tmdb_id = ?)",
            (_TRIED_ANOTHER_CLEARED, kind, TRIED_ANOTHER, tmdb_id),
        ).rowcount
    return bool(cleared)


def replacements_asked_again(conn: sqlite3.Connection, since: str) -> list[sqlite3.Row]:
    """The grabs (id, kind, tmdb_id, title) whose replacement of a file a person had another copy
    looked for, at or after *since*: while the movie or an episode it was for still has a file,
    and no grab of those since got to the client but one that failed, or is kept as only a part."""
    # Imported here: the import writes through this module.
    from mediaman.domain.engine.importing.run import KEPT_SQL

    return conn.execute(
        "SELECT g.id, g.kind, t.tmdb_id, t.title FROM engine_grabs g JOIN ("
        " SELECT 'movie' AS kind, id, tmdb_id, title FROM engine_movies UNION ALL"
        " SELECT 'tv', id, tmdb_id, title FROM engine_series"
        ") t ON t.kind = g.kind AND t.id = g.title_id"
        " WHERE g.state = 'cancelled' AND g.origin = 'upgrade' AND g.last_error = ?"
        " AND g.state_since >= ? AND EXISTS (SELECT 1 FROM engine_grab_items i"
        " LEFT JOIN engine_movies m ON m.id = i.movie_id"
        " LEFT JOIN engine_episodes e ON e.id = i.episode_id"
        " WHERE i.grab_id = g.id AND COALESCE(m.file_id, e.file_id) IS NOT NULL)"
        " AND NOT EXISTS (SELECT 1 FROM engine_grab_items i"
        " JOIN engine_grab_items j ON j.episode_id = i.episode_id OR j.movie_id = i.movie_id"
        " JOIN engine_grabs n ON n.id = j.grab_id"
        " WHERE i.grab_id = g.id AND n.id > g.id AND n.state != 'failed'"
        f" AND n.id NOT IN (SELECT g.id FROM engine_grabs g WHERE {KEPT_SQL} OR {LET_GO_SQL}))",
        (TRIED_ANOTHER, since),
    ).fetchall()


def grab_units(conn: sqlite3.Connection, grab_id: int) -> list[tuple[str, int, int]]:
    """The movie (season -1) or each season of a show a grab is for, as failures count them."""
    rows = conn.execute(
        "SELECT DISTINCT g.kind, g.title_id, COALESCE(e.season_number, -1) AS season"
        " FROM engine_grabs g JOIN engine_grab_items i ON i.grab_id = g.id"
        " LEFT JOIN engine_episodes e ON e.id = i.episode_id WHERE g.id = ? ORDER BY season",
        (grab_id,),
    ).fetchall()
    return [(r["kind"], r["title_id"], r["season"]) for r in rows]


# === Imports ===


#: Whether the import of a row of ``engine_grabs`` named g only waits, with a file still to go
#: in and none put in place: until then it can be stopped.
IMPORT_WAITS_SQL = (
    "(g.state = 'importing' AND EXISTS (SELECT 1 FROM engine_import_steps s"
    " WHERE s.grab_id = g.id AND s.step = 'planned') AND NOT EXISTS (SELECT 1"
    " FROM engine_import_steps s WHERE s.grab_id = g.id AND s.step NOT IN ('planned', 'failed')))"
)


def import_waits(conn: sqlite3.Connection, grab_id: int) -> bool:
    """IMPORT_WAITS_SQL of one grab."""
    return (
        _one(conn, f"SELECT 1 FROM engine_grabs g WHERE id = ? AND {IMPORT_WAITS_SQL}", grab_id)
        is not None
    )


def cancel_waiting_import(conn: sqlite3.Connection, grab_id: int, now: str, *, error: str) -> bool:
    """Cancel a grab whose import only waits, as cancel_grab does; an import that takes one of
    its steps up meanwhile finds it failed, and stops. False, with nothing written, for another."""
    with own_transaction(conn):
        if not import_waits(conn, grab_id):
            return False
        conn.execute(
            "UPDATE engine_import_steps SET step = ?, error = ?, updated_at = ?"
            " WHERE grab_id = ? AND step = 'planned'",
            (IMPORT_FAILED, error, now, grab_id),
        )
        conn.execute(
            "UPDATE engine_grabs SET state = 'cancelled', state_since = ?, updated_at = ?,"
            " last_error = ? WHERE id = ?",
            (now, now, error, grab_id),
        )
        conn.execute("UPDATE engine_grab_items SET active = 0 WHERE grab_id = ?", (grab_id,))
        _grab_event(conn, "cancelled", grab_id, now)
        _await_its_files(conn, grab_id)
    return True


def doubted_since(conn: sqlite3.Connection, grab_id: int) -> str | None:
    """Since when the grab's import waits for someone who may only be watching."""
    row = _one(conn, "SELECT doubted_since FROM engine_grabs WHERE id = ?", grab_id)
    return None if row is None else row["doubted_since"]


def doubt_since(conn: sqlite3.Connection, grab_id: int, since: str | None) -> None:
    with own_transaction(conn):
        conn.execute("UPDATE engine_grabs SET doubted_since = ? WHERE id = ?", (since, grab_id))


def begin_import_step(
    conn: sqlite3.Connection,
    grab_id: int,
    source_path: str,
    now: str,
    *,
    temp_path: str | None = None,
    target_path: str | None = None,
    old_file_id: int | None = None,
) -> int:
    """Record the plan for one import, before any file is touched."""
    with own_transaction(conn):
        cur = conn.execute(
            "INSERT INTO engine_import_steps (grab_id, source_path, temp_path, target_path,"
            " old_file_id, step, updated_at) VALUES (?, ?, ?, ?, ?, 'planned', ?)",
            (grab_id, source_path, temp_path, target_path, old_file_id, now),
        )
    return int(cur.lastrowid or 0)


def wait_import_step(conn: sqlite3.Connection, step_id: int) -> None:
    """Take a step whose file was not put in place back to planned, to wait there."""
    with own_transaction(conn):
        conn.execute(
            "UPDATE engine_import_steps SET step = 'planned' WHERE id = ? AND step = 'transferring'",
            (step_id,),
        )


def advance_import_step(
    conn: sqlite3.Connection, step_id: int, step: str, now: str, *, error: str | None = None
) -> None:
    """Move an import to its next step, or to ``failed``; nothing else, and nothing after done."""
    _check(step, (*IMPORT_STEPS, IMPORT_FAILED), "import step")
    with own_transaction(conn):
        row = _one(conn, "SELECT step FROM engine_import_steps WHERE id = ?", step_id)
        if row is None:
            raise LookupError(f"no import step {step_id}")
        current = row["step"]
        allowed: set[str] = set()
        if current in IMPORT_STEPS[:-1]:
            allowed = {IMPORT_STEPS[IMPORT_STEPS.index(current) + 1], IMPORT_FAILED}
        if step not in allowed:
            raise ValueError(f"an import cannot go from {current} to {step}")
        conn.execute(
            "UPDATE engine_import_steps SET step = ?, error = ?, updated_at = ? WHERE id = ?",
            (step, error, now, step_id),
        )


# === Blocklist ===


def add_blocklist(
    conn: sqlite3.Connection,
    kind: str,
    title_id: int,
    release_title: str,
    now: str,
    *,
    guid: str | None = None,
    indexer_id: int | None = None,
    published_at: str | None = None,
    size_bytes: int | None = None,
    reason: str | None = None,
) -> int:
    _check(kind, _KINDS, "kind")
    with own_transaction(conn):
        cur = conn.execute(
            "INSERT INTO engine_blocklist (kind, title_id, release_title, guid, indexer_id,"
            " published_at, size_bytes, reason, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                kind,
                title_id,
                release_title,
                guid,
                indexer_id,
                published_at,
                size_bytes,
                reason,
                now,
            ),
        )
    return int(cur.lastrowid or 0)


def is_blocklisted(
    conn: sqlite3.Connection,
    kind: str,
    release_title: str,
    *,
    guid: str | None = None,
    indexer_id: int | None = None,
    published_at: str | None = None,
    title_id: int | None = None,
) -> bool:
    """Whether any entry blocks the release (``block_reasons``)."""
    reasons = block_reasons(
        conn,
        kind,
        release_title,
        guid=guid,
        indexer_id=indexer_id,
        published_at=published_at,
        title_id=title_id,
    )
    return any(True for _ in reasons)


def block_reasons(
    conn: sqlite3.Connection,
    kind: str,
    release_title: str,
    *,
    guid: str | None = None,
    indexer_id: int | None = None,
    published_at: str | None = None,
    title_id: int | None = None,
) -> Iterator[str]:
    """The reason, empty for none, of each entry of this kind with the same guid, or the same
    release title from the same indexer (or both without one) published within
    BLOCKLIST_TIME_SLACK. An entry for being of another show counts for the title it was made for
    alone, *title_id*.

    Matching on the title needs a readable time on both sides, so an entry without
    one blocks only its own guid.
    """
    _check(kind, _KINDS, "kind")
    if guid is not None:
        for row in conn.execute(
            f"SELECT reason FROM engine_blocklist WHERE kind = ? AND guid = ? AND {_BLOCKS_SQL}",
            (kind, guid, title_id),
        ).fetchall():
            yield row["reason"] or ""
    published = parse_iso_utc(published_at)
    if published is None:
        return
    rows = conn.execute(
        "SELECT reason, published_at FROM engine_blocklist"
        " WHERE kind = ? AND release_title = ? AND indexer_id IS ? AND published_at IS NOT NULL"
        f" AND {_BLOCKS_SQL}",
        (kind, release_title, indexer_id, title_id),
    ).fetchall()
    for row in rows:
        listed = parse_iso_utc(row["published_at"])
        if listed is not None and abs(listed - published) <= BLOCKLIST_TIME_SLACK:
            yield row["reason"] or ""


def blocklist_of(conn: sqlite3.Connection, kind: str, title_id: int) -> list[sqlite3.Row]:
    """The title's entries, newest first, each with its indexer's name (None once the
    indexer is gone)."""
    _check(kind, _KINDS, "kind")
    return conn.execute(
        "SELECT b.id, b.release_title, b.reason, b.created_at, i.name AS indexer"
        " FROM engine_blocklist b LEFT JOIN engine_indexers i ON i.id = b.indexer_id"
        " WHERE b.kind = ? AND b.title_id = ? ORDER BY b.created_at DESC, b.id DESC",
        (kind, title_id),
    ).fetchall()


def remove_blocklist(
    conn: sqlite3.Connection,
    kind: str,
    title_id: int,
    ids: Iterable[int] | None = None,
    *,
    now: str | None = None,
) -> int:
    """Remove these entries of the title (None: all of them); how many went. An id of another
    title is left alone. A season they tell of another show's downloads for starts its counts
    again: without them those would read as failures of its own."""
    _check(kind, _KINDS, "kind")
    picked = None if ids is None else sorted(set(ids))
    with own_transaction(conn):
        seasons = conn.execute(
            f"SELECT DISTINCT e.season_number{_BLOCKED_SQL}"
            f" WHERE b.kind = 'tv' AND b.kind = ? AND b.title_id = ? AND {_WRONG_SQL}"
            " AND (? IS NULL OR b.id IN (SELECT value FROM json_each(?)))",
            (kind, title_id, *(2 * [None if picked is None else json.dumps(picked)])),
        ).fetchall()
        stamp = now or now_iso()
        for (season,) in seasons:
            conn.execute(RESET_ATTEMPTS_SQL, (kind, title_id, season, stamp))
            count_anew(conn, title_id, season, stamp)
        if picked is None:
            cur = conn.execute(
                "DELETE FROM engine_blocklist WHERE kind = ? AND title_id = ?", (kind, title_id)
            )
            return cur.rowcount
        gone = 0
        for start in range(0, len(picked), 500):
            chunk = picked[start : start + 500]
            marks = ", ".join("?" for _ in chunk)
            cur = conn.execute(
                f"DELETE FROM engine_blocklist WHERE kind = ? AND title_id = ? AND id IN ({marks})",
                (kind, title_id, *chunk),
            )
            gone += cur.rowcount
        return gone


def unblock_reason(conn: sqlite3.Connection, kind: str, title_id: int, reason: str) -> None:
    """Remove the title's entries made for this *reason*."""
    _check(kind, _KINDS, "kind")
    with own_transaction(conn):
        conn.execute(
            "DELETE FROM engine_blocklist WHERE kind = ? AND title_id = ? AND reason = ?",
            (kind, title_id, reason),
        )


# === Releases a person chose before they were downloaded ===

#: What the ``engine_meta`` keys of a title's choices start with. One stands until its release goes
#: to the download client, is refused or is offered no more, so it outlives a restart and the
#: searches made meanwhile.
_CHOSEN = "chosen:"
#: Searches further apart than this, as while mediaman was off, tell nothing of the time between.
UNWATCHED = timedelta(days=8)
#: How long a release a person chose is looked for that no search sees any more, and none can tell
#: to be gone; and how long room is kept wanted for one that nothing at all is heard of.
CHOICE_LASTS = timedelta(days=14)
#: How long after a search first missed such a release another must miss it too for it to be gone: a
#: title is searched for at most daily, or weekly, once its first searches are over, so the next
#: one tells.
GONE_AFTER = timedelta(hours=6)


def chosen_releases(conn: sqlite3.Connection, kind: str, title_id: int) -> list[dict[str, Any]]:
    """The releases a person said are the title's, each as its ``season`` (of the search that found
    it), the ``episodes`` it is to bring, ``of`` how many it was chosen for, ``pack``, whether it is
    a season's, ``copies``, the
    (indexer id, guid) of each post of it, ``ways``, of each the queries that brought it, and
    ``wish``, all it takes to wait for its room whatever later searches find; one an earlier version
    kept lacks the last two. ``looked``, ``missing``, since when each post is, ``gone``, whether it
    is, ``tried``, the queries answered without it since it was last missed or seen, ``seen``, when
    a search last saw one, and ``told``, when one last told of any, are kept by ``look_for_chosen``;
    ``silent``, when each query last got no answer, by ``note_silent``."""
    row = _one(conn, "SELECT value FROM engine_meta WHERE key = ?", f"{_CHOSEN}{kind}:{title_id}")
    return [
        {**one, "copies": [(i, g) for i, g in one["copies"]]}
        for one in json.loads(row["value"] if row else "[]")
    ]


def titles_chosen_for(conn: sqlite3.Connection) -> list[tuple[str, int]]:
    """The kind and id of each title a person chose a release for."""
    rows = conn.execute("SELECT key FROM engine_meta WHERE key LIKE ?", (f"{_CHOSEN}%",)).fetchall()
    return [(kind, int(title_id)) for r in rows for _, kind, title_id in [r["key"].split(":")]]


def choose_release(conn: sqlite3.Connection, job_id: int, rank: int, *, outcome: str) -> None:
    """A person said that what the search *job_id* found at *rank* is its title's: it is in doubt no
    longer, and the search ended as *outcome*."""
    with own_transaction(conn):
        job = _one(conn, "SELECT * FROM engine_search_jobs WHERE id = ?", job_id)
        copies = _copies(conn, job_id, rank)
        if job is None or not copies:
            return
        posts = [(c["indexer_id"], c["guid"]) for c in copies]
        kept = [json.loads(c["parsed"] or "{}") for c in copies]
        episodes, pack = kept[0].get("episode_ids") or [], bool(kept[0].get("season_pack"))
        ways = [one.get("ways") or [] for one in kept]
        wish = {
            "ref": f"wish-{job_id}-{rank}",
            "name": copies[0]["release_title"],
            "size": max(c["size_bytes"] or 0 for c in copies),
            "reason": job["reason"],
            "requested_by": job["requested_by"],
            "posts": [{k: c[k] for k in _POST} for c in copies],
            "tries": 0,
            "after": "",
        }
        # This one is what they want for all it brings: another stands only for what it has beside.
        others = [
            one
            for one in _without(chosen_releases(conn, job["kind"], job["title_id"]), posts)
            if not set(one["episodes"]) <= set(episodes)
        ]
        _set_chosen(
            conn, job["kind"], job["title_id"],
            [*others, {"season": job["season_number"], "episodes": episodes, "of": len(episodes),
                       "pack": pack, "copies": posts, "ways": ways, "wish": wish}],
        )  # fmt: skip
        conn.execute(
            "UPDATE engine_release_candidates SET parsed = json_set(parsed, '$.unsure', json('false'))"
            " WHERE search_job_id = ? AND rank = ?",
            (job_id, rank),
        )
        conn.execute("UPDATE engine_search_jobs SET outcome = ? WHERE id = ?", (outcome, job_id))


def add_post(
    conn: sqlite3.Connection, kind: str, title_id: int, ref: str, post: Mapping[str, Any], way: str
) -> None:
    """The chosen release that waits as *ref* has another *post* too, which the query *way* brought."""
    with own_transaction(conn):
        chosen = chosen_releases(conn, kind, title_id)
        for one in chosen:
            if one.get("wish", {}).get("ref") != ref:
                continue
            had = len(one["copies"])
            for part, first, its in (
                ("ways", [], [way]),
                ("missing", None, None),
                ("gone", False, False),
                ("tried", {}, {}),
            ):
                one[part] = [*(one.get(part) or [first] * had), its]
            one["copies"].append((post["indexer_id"], post["guid"]))
            one["wish"]["posts"].append({k: post[k] for k in _POST})
        _set_chosen(conn, kind, title_id, chosen)


class Look(NamedTuple):
    """What a search told of one post of a chosen release."""

    #: The queries that brought it.
    seen: frozenset[str] = frozenset()
    #: Those answered without it, each with whether the answer was read to its end.
    missed: Mapping[str, bool] = {}
    #: All that have to be answered so for the post to be missed, over as many searches as it takes.
    needs: frozenset[str] = frozenset()
    #: Its indexer answered all it was asked: the time since the search before counts.
    heard: bool = False


def look_for_chosen(
    conn: sqlite3.Connection,
    kind: str,
    title_id: int,
    posts: Sequence[tuple[int | None, str]],
    now: datetime,
    looks: Sequence[Look],
) -> list[bool]:
    """Which of *posts*, of one choice, are gone, by *looks*, what the search made *now* told of each.
    One is gone as every query that brings it was answered without it, and was so before: where all
    were read to their end ``GONE_AFTER`` before, else ``CHOICE_LASTS``. The time before a search its
    indexer did not answer, or that came long after the one before, does not count."""
    of, gone = set(posts), [False] * len(posts)
    seen = any(look.seen for look in looks)
    with own_transaction(conn):
        chosen = chosen_releases(conn, kind, title_id)
        for one in chosen:
            if of != set(one["copies"]):
                continue
            looked = parse_iso_utc(one.get("looked"))
            gap = max(now - looked, timedelta(0)) if looked else timedelta(0)
            missing = one.get("missing") or [None] * len(posts)
            ways, gone = one.get("ways") or [[] for _ in posts], one.get("gone") or gone
            tried = one.get("tried") or [{} for _ in posts]
            for n, look in enumerate(looks):
                if look.seen:
                    ways[n] = sorted({*ways[n], *look.seen})
                    missing[n], gone[n], tried[n] = None, False, {}
                    continue
                since = parse_iso_utc(missing[n])
                if since and (gap > UNWATCHED or not look.heard):
                    since += gap
                if not (look.heard or seen):
                    gone[n] = False  # it may be back
                tried[n] |= look.missed
                all_told = bool(look.needs) and look.needs <= tried[n].keys()
                # Where it is not known how it was found, any miss makes it doubtful.
                if since is None and (all_told or (look.missed and not ways[n])):
                    since = now
                if since and all_told:
                    ended = ways[n] and all(tried[n][way] for way in look.needs)
                    gone[n] = gone[n] or now - since >= (GONE_AFTER if ended else CHOICE_LASTS)
                    tried[n] = {}
                missing[n] = since.isoformat() if since else None
            one |= {
                "looked": now.isoformat(), "ways": ways, "missing": missing, "gone": gone,
                "tried": tried,
            }  # fmt: skip
            if seen or not one.get("seen"):
                one["seen"] = now.isoformat()
            if seen or any(look.missed for look in looks):
                one["told"] = now.isoformat()
        _set_chosen(conn, kind, title_id, chosen)
    return gone


def note_silent(
    conn: sqlite3.Connection,
    kind: str,
    title_id: int,
    posts: Collection[tuple[int | None, str]],
    queries: Iterable[str],
    now: datetime,
) -> None:
    """None of the *queries* (``silent_key``) asked for the choice of *posts* got an answer *now*."""
    with own_transaction(conn):
        chosen = chosen_releases(conn, kind, title_id)
        for one in chosen:
            if set(posts) == set(one["copies"]):
                one["silent"] = one.get("silent", {}) | dict.fromkeys(queries, now.isoformat())
        _set_chosen(conn, kind, title_id, chosen)


def silent_key(indexer_id: int, way: str) -> str:
    """What a query is kept under in the ``silent`` of a choice."""
    return f"{indexer_id} {way}"


def put_off_chosen(
    conn: sqlite3.Connection, kind: str, title_id: int, ref: str, *, tries: int, after: str
) -> None:
    """No search is to be made for the chosen release that waits as *ref* until *after*, *tries*
    having been made with room for it."""
    with own_transaction(conn):
        chosen = chosen_releases(conn, kind, title_id)
        for one in chosen:
            if one.get("wish", {}).get("ref") == ref:
                one["wish"] |= {"tries": tries, "after": after}
        _set_chosen(conn, kind, title_id, chosen)


def refuse_release(
    conn: sqlite3.Connection, job_id: int, rank: int, now: str, *, reason: str
) -> None:
    """Blocklist what the search *job_id* found at *rank* for its title, and find it no more."""
    with own_transaction(conn):
        conn.execute(
            "INSERT INTO engine_blocklist (kind, title_id, release_title, guid, indexer_id,"
            " published_at, size_bytes, reason, created_at)"
            " SELECT j.kind, j.title_id, c.release_title, c.guid, c.indexer_id, c.published_at,"
            "  c.size_bytes, ?, ? FROM engine_release_candidates c"
            " JOIN engine_search_jobs j ON j.id = c.search_job_id"
            " WHERE c.search_job_id = ? AND c.rank = ?",
            (reason, now, job_id, rank),
        )
        conn.execute(
            "UPDATE engine_release_candidates SET rank = NULL WHERE search_job_id = ? AND rank = ?",
            (job_id, rank),
        )


def narrow_chosen(
    conn: sqlite3.Connection,
    kind: str,
    title_id: int,
    posts: Collection[tuple[int | None, str]],
    episodes: Sequence[int],
) -> None:
    """The choice of *posts* stands for these of its *episodes* alone, as the others came."""
    with own_transaction(conn):
        chosen = chosen_releases(conn, kind, title_id)
        for one in chosen:
            if set(posts) == set(one["copies"]):
                one["episodes"] = list(episodes)
        _set_chosen(conn, kind, title_id, chosen)


def forget_chosen(
    conn: sqlite3.Connection,
    kind: str,
    title_id: int,
    posts: Iterable[tuple[int | None, str]],
) -> None:
    """The choices any of *posts* is a copy of stand no longer."""
    with own_transaction(conn):
        chosen = chosen_releases(conn, kind, title_id)
        left = _without(chosen, posts)
        if len(left) != len(chosen):
            _set_chosen(conn, kind, title_id, left)


#: What tells a post of a release from another.
_POST = ("guid", "indexer_id", "release_title", "published_at")


def _copies(conn: sqlite3.Connection, job_id: int, rank: int) -> list[sqlite3.Row]:
    return conn.execute(
        f"SELECT {', '.join(_POST)}, size_bytes, parsed FROM engine_release_candidates"  # nosec B608
        " WHERE search_job_id = ? AND rank = ?",
        (job_id, rank),
    ).fetchall()


def _without(
    chosen: Iterable[dict[str, Any]], posts: Iterable[tuple[int | None, str]]
) -> list[dict[str, Any]]:
    gone = set(posts)
    return [one for one in chosen if gone.isdisjoint(one["copies"])]


def _set_chosen(
    conn: sqlite3.Connection, kind: str, title_id: int, chosen: list[dict[str, Any]]
) -> None:
    key = f"{_CHOSEN}{kind}:{title_id}"
    if chosen:
        conn.execute(
            "INSERT OR REPLACE INTO engine_meta (key, value) VALUES (?, ?)",
            (key, json.dumps(chosen)),
        )
    else:
        conn.execute("DELETE FROM engine_meta WHERE key = ?", (key,))


# === Search failures ===


def record_failure(
    conn: sqlite3.Connection,
    kind: str,
    title_id: int,
    now: str,
    *,
    season_number: int = -1,
    next_search_at: str | None = None,
) -> bool:
    """Count a failed search; True only on the call that reaches the cap and gives up."""
    _check(kind, _KINDS, "kind")
    with own_transaction(conn):
        return _count_failure(conn, kind, title_id, season_number, now, next_search_at)


def _count_failure(
    conn: sqlite3.Connection,
    kind: str,
    title_id: int,
    season_number: int,
    now: str,
    next_search_at: str | None,
    *,
    grab_id: int | None = None,
    reason: str = "",
) -> bool:
    row = (kind, title_id, season_number)
    before = _one(
        conn,
        f"SELECT {GAVE_UP_SQL} FROM engine_wanted_attempts a"
        " WHERE a.kind = ? AND a.title_id = ? AND a.season_number = ?",
        *row,
    )
    conn.execute(
        "INSERT INTO engine_wanted_attempts (kind, title_id, season_number, failures,"
        " last_search_at, next_search_at) VALUES (?, ?, ?, 1, ?, ?)"
        " ON CONFLICT (kind, title_id, season_number) DO UPDATE SET"
        " failures = failures + 1, last_search_at = excluded.last_search_at,"
        " next_search_at = excluded.next_search_at",
        (kind, title_id, season_number, now, next_search_at),
    )
    if (before is not None and before[0]) or (
        kind == "tv" and reason.startswith((OTHER_SHOW, MAYBE_OTHER_SHOW))
    ):
        return False
    cur = conn.execute(
        "UPDATE engine_wanted_attempts AS a SET gave_up_at = ?"
        " WHERE a.kind = ? AND a.title_id = ? AND a.season_number = ?"
        f" AND a.failures - {_ANOTHERS_SQL} >= ?",
        (now, *row, FAILURE_CAP),
    )
    gave_up = cur.rowcount == 1
    if gave_up:
        _gave_up_event(conn, kind, title_id, season_number, now, grab_id, reason)
    return gave_up


def count_anew(conn: sqlite3.Connection, series_id: int, season: int, now: str) -> None:
    """A person asks for the season again: of its wrong copies only those from now on count. Lands
    with the caller's change, so only inside its transaction."""
    if not conn.in_transaction:
        raise OpenTransactionError("count anew inside the transaction of what is asked for")
    conn.execute(_COUNT_ANEW_SQL, (series_id, season, now))


def wrong_copies(
    conn: sqlite3.Connection, series_id: int | None = None
) -> dict[tuple[int, int], int]:
    """How many downloads for each season, by its show's id and its number, were another show's, or
    may be, since a person last asked for it; of one show, or of all."""
    rows = conn.execute(
        f"SELECT g.title_id, e.season_number, COUNT(DISTINCT g.id){_BLOCKED_SQL}"
        " LEFT JOIN engine_meta m"
        " ON m.key = 'wrong_from:' || g.title_id || ':' || e.season_number"
        f" WHERE b.kind = 'tv' AND (? IS NULL OR b.title_id = ?) AND {_WRONG_SQL}"
        f" AND b.reason NOT LIKE '{MAYBE_OTHER_SHOW}{FILE_STAYS}%' AND NOT {_UNLIKE_THE_FILE_SQL}"
        # Not one a person said is the show's.
        " AND g.picked = 0 AND g.state != 'imported' AND b.created_at > COALESCE(m.value, '')"
        " GROUP BY g.title_id, e.season_number",
        (series_id, series_id),
    )
    return {(row[0], row[1]): row[2] for row in rows}


def reset_attempts(
    conn: sqlite3.Connection, kind: str, title_id: int, now: str, *, season_number: int = -1
) -> None:
    """Forget the failures, so the title is searched for again."""
    _check(kind, _KINDS, "kind")
    with own_transaction(conn):
        conn.execute(RESET_ATTEMPTS_SQL, (kind, title_id, season_number, now))


# Shared with redownload, which resets inside its own transaction.
RESET_ATTEMPTS_SQL = (
    "INSERT INTO engine_wanted_attempts (kind, title_id, season_number, failures, reset_at)"
    " VALUES (?, ?, ?, 0, ?) ON CONFLICT (kind, title_id, season_number) DO UPDATE SET"
    " failures = 0, gave_up_at = NULL, next_search_at = NULL, reset_at = excluded.reset_at"
)


# === Events ===


def mark_retrying(conn: sqlite3.Connection, grab_id: int) -> bool:
    """Flag the failed event of a grab as retrying when another grab now holds any of its
    episodes or its movie; False when there is no such event or no such grab."""
    with own_transaction(conn):
        cur = conn.execute(
            "UPDATE engine_events SET retrying = 1 WHERE grab_id = ? AND kind = 'failed'"
            " AND EXISTS (SELECT 1 FROM engine_grab_items mine JOIN engine_grab_items other"
            " ON other.episode_id = mine.episode_id OR other.movie_id = mine.movie_id"
            " WHERE mine.grab_id = ? AND other.grab_id != mine.grab_id AND other.active = 1)",
            (grab_id, grab_id),
        )
    return cur.rowcount == 1


def _title(conn: sqlite3.Connection, kind: str, title_id: int) -> sqlite3.Row | None:
    table = "engine_movies" if kind == "movie" else "engine_series"
    return _one(conn, f"SELECT tmdb_id, title FROM {table} WHERE id = ?", title_id)


def _insert_event(
    conn: sqlite3.Connection,
    kind: str,
    now: str,
    *,
    ref: str,
    grab_id: int | None,
    title_kind: str,
    title: sqlite3.Row,
    episodes: Iterable[tuple[int, int]] = (),
    release_name: str = "",
    quality: str = "",
    replaced: bool = False,
    reason: str = "",
) -> None:
    conn.execute(
        "INSERT INTO engine_events (at, kind, ref, grab_id, title_kind, tmdb_id, title, episodes,"
        " release_name, quality, replaced, reason) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            now,
            kind,
            ref,
            grab_id,
            title_kind,
            title["tmdb_id"],
            title["title"],
            json.dumps([list(e) for e in episodes]),
            release_name,
            quality,
            int(replaced),
            reason,
        ),
    )


def _grab_episodes(conn: sqlite3.Connection, grab_id: int) -> list[tuple[int, int]]:
    rows = conn.execute(
        "SELECT e.season_number, e.episode_number FROM engine_grab_items i"
        " JOIN engine_episodes e ON e.id = i.episode_id WHERE i.grab_id = ?"
        " ORDER BY e.season_number, e.episode_number",
        (grab_id,),
    ).fetchall()
    return [(r[0], r[1]) for r in rows]


def _grab_event(conn: sqlite3.Connection, kind: str, grab_id: int, now: str) -> None:
    """Record what became of a grab, from the row as the caller's write left it. A title
    that is gone has nothing to show, so it writes no event."""
    grab = _one(conn, "SELECT * FROM engine_grabs WHERE id = ?", grab_id)
    title = None if grab is None else _title(conn, grab["kind"], grab["title_id"])
    if grab is None or title is None:
        return
    if kind == "grabbed" and _one(
        conn, "SELECT 1 FROM engine_events WHERE grab_id = ? AND kind = 'grabbed'", grab_id
    ):
        return  # a held grab sent again
    if kind == "cancelled" and _one(
        conn, "SELECT 1 FROM engine_events WHERE grab_id = ? AND kind = 'failed'", grab_id
    ):
        return  # over since it failed; only what was kept of it goes
    replaced = kind == "imported" and bool(
        _one(
            conn,
            "SELECT 1 FROM engine_import_steps WHERE grab_id = ? AND old_file_id IS NOT NULL",
            grab_id,
        )
    )
    _insert_event(
        conn,
        kind,
        now,
        ref=grab["tracking_id"],
        grab_id=grab_id,
        title_kind=grab["kind"],
        title=title,
        episodes=_grab_episodes(conn, grab_id),
        release_name=grab["release_title"],
        quality=grab["quality_name"] or "",
        replaced=replaced,
        reason=(grab["last_error"] or "") if kind in ("failed", "cancelled") else "",
    )


def _gave_up_event(
    conn: sqlite3.Connection,
    kind: str,
    title_id: int,
    season: int,
    now: str,
    grab_id: int | None,
    reason: str,
) -> None:
    title = _title(conn, kind, title_id)
    if title is None:
        return
    grab = (
        None if grab_id is None else _one(conn, "SELECT * FROM engine_grabs WHERE id = ?", grab_id)
    )
    if grab is None:
        suffix = "" if season < 0 else f"-s{season}"
        ref, release_name, quality, episodes = (
            f"search-{kind}-{title['tmdb_id']}{suffix}",
            "",
            "",
            [],
        )
    else:
        ref, release_name, quality = (
            grab["tracking_id"],
            grab["release_title"],
            grab["quality_name"] or "",
        )
        episodes = [e for e in _grab_episodes(conn, grab["id"]) if e[0] == season]
    _insert_event(
        conn,
        "gave_up",
        now,
        ref=ref,
        grab_id=grab_id,
        title_kind=kind,
        title=title,
        episodes=episodes,
        release_name=release_name,
        quality=quality,
        reason=reason,
    )


# === Plex scans ===


def plan_scan(conn: sqlite3.Connection, section_id: str, folder: str, now: str) -> int:
    """Ask for a scan of a folder; a request for one still planned is the same request."""
    with own_transaction(conn):
        row = _one(
            conn,
            "SELECT id FROM engine_plex_scans WHERE section_id = ? AND folder = ?"
            " AND state = 'planned'",
            section_id,
            folder,
        )
        if row is not None:
            return int(row["id"])
        cur = conn.execute(
            "INSERT INTO engine_plex_scans (section_id, folder, requested_at, state)"
            " VALUES (?, ?, ?, 'planned')",
            (section_id, folder, now),
        )
    return int(cur.lastrowid or 0)


def claim_scan(conn: sqlite3.Connection, scan_id: int) -> bool:
    """Mark a planned scan as being sent; False when it is not planned (another sender won)."""
    with own_transaction(conn):
        cur = conn.execute(
            "UPDATE engine_plex_scans SET state = 'sending' WHERE id = ? AND state = 'planned'",
            (scan_id,),
        )
    return cur.rowcount == 1


def set_scan_state(conn: sqlite3.Connection, scan_id: int, state: str, now: str) -> None:
    """Move a scan along an allowed transition; 'sent' only follows a claim."""
    _check(state, SCAN_STATES, "scan state")
    with own_transaction(conn):
        row = _one(conn, "SELECT state FROM engine_plex_scans WHERE id = ?", scan_id)
        if row is None:
            raise LookupError(f"no scan {scan_id}")
        if state not in SCAN_TRANSITIONS[row["state"]]:
            raise ValueError(f"a scan cannot go from {row['state']} to {state}")
        conn.execute(
            "UPDATE engine_plex_scans SET state = ?, sent_at = CASE WHEN ? = 'sent' THEN ?"
            " ELSE sent_at END WHERE id = ?",
            (state, state, now, scan_id),
        )
