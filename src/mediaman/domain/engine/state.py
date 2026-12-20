"""The engine's state tables: searches, grabs, imports, blocklist, failures, scans.

Each write commits before it returns, so a caller can record its intent, then do
the outside effect (send to the client, delete a file) and never lose the record
to a crash. The schema has no CHECK on value lists, so this module is the one
place that validates them.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Mapping
from typing import Any

from mediaman.platform.db import write_transaction

GRAB_ORIGINS = frozenset({"press", "rss", "upgrade", "backlog", "retry"})
SEARCH_REASONS = frozenset({"press", "new_episode", "cutoff", "backlog", "retry"})
IMPORT_STEPS = ("planned", "transferring", "verified", "recorded", "old_removed", "done")
IMPORT_FAILED = "failed"
SCAN_STATES = frozenset({"planned", "sent", "failed"})

GRAB_TRANSITIONS: dict[str, frozenset[str]] = {
    "sending": frozenset({"queued", "failed", "held"}),
    "queued": frozenset({"downloading", "failed", "cancelled"}),
    "downloading": frozenset({"completed", "failed", "cancelled"}),
    "completed": frozenset({"importing"}),
    "importing": frozenset({"imported", "failed"}),
    "held": frozenset({"sending", "cancelled"}),
    "imported": frozenset(),
    "failed": frozenset(),
    "cancelled": frozenset(),
}
GRAB_STATES = frozenset(GRAB_TRANSITIONS)
# A grab in one of these states no longer holds its episodes or movie.
_FINISHED = frozenset({"imported", "failed", "cancelled"})

FAILURE_CAP = 8
_KINDS = frozenset({"movie", "tv"})
_GRAB_COLUMNS = frozenset(
    {
        "guid", "indexer_id", "client_id", "client_job_id", "size_bytes", "quality_source",
        "quality_resolution", "quality_modifier", "quality_name", "revision_version",
        "revision_real", "priority", "requested_by",
    }
)  # fmt: skip


class GrabRefused(Exception):
    """An episode or movie of the grab already has an active grab."""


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
    with write_transaction(conn):
        cur = conn.execute(
            "INSERT INTO engine_search_jobs (kind, title_id, season_number, reason, priority,"
            " requested_by, created_at, started_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (kind, title_id, season_number, reason, priority, requested_by, now, now),
        )
    return int(cur.lastrowid or 0)


def finish_search_job(conn: sqlite3.Connection, job_id: int, outcome: str, now: str) -> None:
    with write_transaction(conn):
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
    with write_transaction(conn):
        conn.executemany(
            "INSERT INTO engine_release_candidates (search_job_id, guid, indexer_id,"
            " release_title, size_bytes, published_at, parsed, rank, rejection, expires_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
    return len(rows)


def purge_expired_candidates(conn: sqlite3.Connection, now: str) -> int:
    with write_transaction(conn):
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
    **columns: Any,
) -> int:
    """Write a grab in state ``sending`` with its active items, before it is sent.

    Raises GrabRefused when any episode or the movie already has an active grab;
    nothing is written then.
    """
    _check(kind, _KINDS, "kind")
    _check(origin, GRAB_ORIGINS, "grab origin")
    for name in columns:
        _check(name, _GRAB_COLUMNS, "grab column")
    episodes = list(episode_ids)
    if (kind == "movie") != (movie_id is not None) or (kind == "movie") == bool(episodes):
        raise ValueError("a movie grab needs a movie id and a tv grab needs episode ids")
    names = ["tracking_id", "kind", "title_id", "release_title", "origin", "created_at"]
    values = [tracking_id, kind, title_id, release_title, origin, now]
    names += ["updated_at", *columns]
    values += [now, *columns.values()]
    marks = ", ".join("?" * len(names))
    try:
        with write_transaction(conn):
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


def set_grab_state(
    conn: sqlite3.Connection,
    grab_id: int,
    new_state: str,
    now: str,
    *,
    error: str | None = None,
    our_fault: bool | None = None,
    client_job_id: str | None = None,
) -> None:
    """Move a grab along an allowed transition; leaving the active states frees its items."""
    _check(new_state, GRAB_STATES, "grab state")
    with write_transaction(conn):
        row = _one(conn, "SELECT state FROM engine_grabs WHERE id = ?", grab_id)
        if row is None:
            raise LookupError(f"no grab {grab_id}")
        if new_state not in GRAB_TRANSITIONS[row["state"]]:
            raise ValueError(f"a grab cannot go from {row['state']} to {new_state}")
        conn.execute(
            "UPDATE engine_grabs SET state = ?, updated_at = ?,"
            " last_error = COALESCE(?, last_error), our_fault = COALESCE(?, our_fault),"
            " client_job_id = COALESCE(?, client_job_id) WHERE id = ?",
            (
                new_state,
                now,
                error,
                None if our_fault is None else int(our_fault),
                client_job_id,
                grab_id,
            ),
        )
        if new_state in _FINISHED:
            conn.execute("UPDATE engine_grab_items SET active = 0 WHERE grab_id = ?", (grab_id,))


# === Imports ===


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
    with write_transaction(conn):
        cur = conn.execute(
            "INSERT INTO engine_import_steps (grab_id, source_path, temp_path, target_path,"
            " old_file_id, step, updated_at) VALUES (?, ?, ?, ?, ?, 'planned', ?)",
            (grab_id, source_path, temp_path, target_path, old_file_id, now),
        )
    return int(cur.lastrowid or 0)


def advance_import_step(
    conn: sqlite3.Connection, step_id: int, step: str, now: str, *, error: str | None = None
) -> None:
    """Move an import forward, or to ``failed``; going back or standing still is refused."""
    _check(step, (*IMPORT_STEPS, IMPORT_FAILED), "import step")
    with write_transaction(conn):
        row = _one(conn, "SELECT step FROM engine_import_steps WHERE id = ?", step_id)
        if row is None:
            raise LookupError(f"no import step {step_id}")
        current = row["step"]
        if current not in IMPORT_STEPS or (
            step != IMPORT_FAILED and IMPORT_STEPS.index(step) <= IMPORT_STEPS.index(current)
        ):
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
    with write_transaction(conn):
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
    release_title: str,
    *,
    guid: str | None = None,
    indexer_id: int | None = None,
    published_at: str | None = None,
) -> bool:
    """True for the same guid, or the same title from the same indexer at the same time."""
    row = _one(
        conn,
        "SELECT 1 FROM engine_blocklist WHERE (? IS NOT NULL AND guid = ?)"
        " OR (release_title = ? AND indexer_id IS ? AND published_at IS ?) LIMIT 1",
        guid,
        guid,
        release_title,
        indexer_id,
        published_at,
    )
    return row is not None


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
    """Count a failed search; True once the cap is reached and the title is given up on."""
    _check(kind, _KINDS, "kind")
    with write_transaction(conn):
        conn.execute(
            "INSERT INTO engine_wanted_attempts (kind, title_id, season_number, failures,"
            " last_search_at, next_search_at) VALUES (?, ?, ?, 1, ?, ?)"
            " ON CONFLICT (kind, title_id, season_number) DO UPDATE SET"
            " failures = failures + 1, last_search_at = excluded.last_search_at,"
            " next_search_at = excluded.next_search_at",
            (kind, title_id, season_number, now, next_search_at),
        )
        row = _one(
            conn,
            "SELECT failures FROM engine_wanted_attempts"
            " WHERE kind = ? AND title_id = ? AND season_number = ?",
            kind,
            title_id,
            season_number,
        )
        capped = row is not None and row["failures"] >= FAILURE_CAP
        if capped:
            conn.execute(
                "UPDATE engine_wanted_attempts SET gave_up_at = COALESCE(gave_up_at, ?)"
                " WHERE kind = ? AND title_id = ? AND season_number = ?",
                (now, kind, title_id, season_number),
            )
    return capped


def reset_attempts(
    conn: sqlite3.Connection, kind: str, title_id: int, now: str, *, season_number: int = -1
) -> None:
    """Forget the failures, so the title is searched for again."""
    with write_transaction(conn):
        conn.execute(
            "UPDATE engine_wanted_attempts SET failures = 0, gave_up_at = NULL,"
            " next_search_at = NULL, reset_at = ?"
            " WHERE kind = ? AND title_id = ? AND season_number = ?",
            (now, kind, title_id, season_number),
        )


# === Plex scans ===


def plan_scan(conn: sqlite3.Connection, section_id: str, folder: str, now: str) -> int:
    """Ask for a scan of a folder; a request for one still planned is the same request."""
    with write_transaction(conn):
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


def set_scan_state(conn: sqlite3.Connection, scan_id: int, state: str, now: str) -> None:
    _check(state, SCAN_STATES, "scan state")
    with write_transaction(conn):
        conn.execute(
            "UPDATE engine_plex_scans SET state = ?, sent_at = CASE WHEN ? = 'sent' THEN ?"
            " ELSE sent_at END WHERE id = ?",
            (state, state, now, scan_id),
        )
