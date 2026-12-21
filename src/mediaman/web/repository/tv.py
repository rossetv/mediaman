"""Repository functions for the TVs to play on, and who they belong to.

Only paired TVs count: a row of any other kind in the table is passed over everywhere.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

from mediaman.shared.audit import security_event_or_raise
from mediaman.shared.time import now_utc, parse_iso_utc

logger = logging.getLogger(__name__)

MAX_TVS_PER_PERSON = 20
# A TV not seen for this long is unpaired: its token is refused from then on.
IDLE_DAYS = 180
_DEFAULT_NAME = "TV"


class SessionEnded(Exception):
    """The session that asks has ended."""


class TooManyTvs(Exception):
    """The person has as many TVs as a person may."""


@dataclass(frozen=True, slots=True)
class Tv:
    id: int
    kind: str
    name: str
    owner: str | None
    owner_id: int | None
    token_hash: str | None
    paired_at: str
    last_seen_at: str | None


_SELECT = (
    "SELECT tvs.id, tvs.kind, tvs.name, u.username AS owner, tvs.owner_id, tvs.token_hash,"
    " tvs.created_at AS paired_at, tvs.last_seen_at"
    " FROM tvs LEFT JOIN admin_users u ON u.id = tvs.owner_id"
)
_PAIRED = "tvs.kind = 'page'"


def _tv(row: sqlite3.Row | None) -> Tv | None:
    return Tv(**dict(row)) if row is not None else None


def find(conn: sqlite3.Connection, tv_id: int) -> Tv | None:
    return _tv(conn.execute(f"{_SELECT} WHERE tvs.id = ? AND {_PAIRED}", (tv_id,)).fetchone())


def find_by_token(
    conn: sqlite3.Connection, token_hash: str, now: datetime | None = None
) -> Tv | None:
    """The paired TV that holds the token; None, and the TV unpaired, where it was last seen more
    than IDLE_DAYS ago. A TV never seen counts as seen now."""
    sql = f"{_SELECT} WHERE tvs.token_hash = ? AND {_PAIRED}"
    tv = _tv(conn.execute(sql, (token_hash,)).fetchone())
    seen = parse_iso_utc(tv.last_seen_at) if tv is not None else None
    if tv is None or seen is None or (now or now_utc()) - seen <= timedelta(days=IDLE_DAYS):
        return tv
    # Inside a caller's transaction it is left for the next look: a commit here would end theirs.
    if not conn.in_transaction:
        with conn:
            gone = conn.execute(
                "DELETE FROM tvs WHERE id = ? AND token_hash = ? AND last_seen_at = ?",
                (tv.id, tv.token_hash, tv.last_seen_at),
            )
            if gone.rowcount:
                security_event_or_raise(
                    conn,
                    event="tv.unpaired",
                    detail={
                        **_which(tv.name, tv.owner),
                        "reason": f"Not used for {IDLE_DAYS} days",
                    },
                )
        logger.info("tv %d: unpaired after %d days unused", tv.id, IDLE_DAYS)
    return None


def is_paired(conn: sqlite3.Connection, token_hash: str, username: str) -> bool:
    """Whether the token is that of a TV paired with *username*, among others or alone."""
    tv = find_by_token(conn, token_hash)
    return tv is not None and is_member(conn, tv.id, username)


def is_member(conn: sqlite3.Connection, tv_id: int, username: str) -> bool:
    """Whether *username* is one of the people the TV is paired with."""
    row = conn.execute(
        "SELECT 1 FROM tv_people p JOIN admin_users u ON u.id = p.user_id"
        " WHERE p.tv_id = ? AND u.username = ?",
        (tv_id, username),
    ).fetchone()
    return row is not None


def quality(conn: sqlite3.Connection, tv_id: int, username: str) -> str | None:
    """The quality *username* last chose on the TV; None where they have chosen none."""
    row = conn.execute(
        "SELECT p.quality FROM tv_people p JOIN admin_users u ON u.id = p.user_id"
        " WHERE p.tv_id = ? AND u.username = ?",
        (tv_id, username),
    ).fetchone()
    return row[0] if row is not None else None


def set_quality(conn: sqlite3.Connection, tv_id: int, username: str, quality: str) -> None:
    with conn:
        conn.execute(
            "UPDATE tv_people SET quality = ? WHERE tv_id = ?"
            " AND user_id = (SELECT id FROM admin_users WHERE username = ?)",
            (quality, tv_id, username),
        )


def people(conn: sqlite3.Connection, tv_id: int) -> list[str]:
    """Everyone the TV is paired with, the first to pair it first."""
    return [name for _, name in members(conn, tv_id)]


def members(conn: sqlite3.Connection, tv_id: int) -> list[tuple[int, str]]:
    """The id and name of everyone the TV is paired with, the first to pair it first."""
    rows = conn.execute(
        "SELECT u.id, u.username FROM tv_people p JOIN admin_users u ON u.id = p.user_id"
        " WHERE p.tv_id = ? ORDER BY p.paired_at, p.user_id",
        (tv_id,),
    )
    return [(row[0], row[1]) for row in rows]


def viewer(conn: sqlite3.Connection, tv_id: int) -> tuple[int, str] | None:
    """The id and name of the person chosen on the TV, while they are one of its people."""
    row = conn.execute(
        "SELECT u.id, u.username FROM tvs JOIN tv_people p ON p.tv_id = tvs.id"
        " AND p.user_id = tvs.viewer_id JOIN admin_users u ON u.id = p.user_id"
        f" WHERE tvs.id = ? AND {_PAIRED}",
        (tv_id,),
    ).fetchone()
    return (row[0], row[1]) if row is not None else None


def viewer_gone(conn: sqlite3.Connection, tv_id: int) -> bool:
    """Whether the person chosen on the TV was unpaired from it, and nobody chosen since."""
    row = conn.execute("SELECT viewer_gone FROM tvs WHERE id = ?", (tv_id,)).fetchone()
    return bool(row and row[0])


def hdr_surround(conn: sqlite3.Connection, tv_id: int) -> bool:
    """Whether the TV plays HDR pictures and surround sound where it decodes them."""
    row = conn.execute("SELECT hdr_surround FROM tvs WHERE id = ?", (tv_id,)).fetchone()
    return bool(row[0]) if row is not None else True


def set_hdr_surround(conn: sqlite3.Connection, tv_id: int, on: bool) -> None:
    with conn:
        conn.execute("UPDATE tvs SET hdr_surround = ? WHERE id = ?", (int(on), tv_id))


def adapt_quality(conn: sqlite3.Connection, tv_id: int) -> str | None:
    """The quality that last played smoothly on the TV on Automatic: "original" or a ladder id."""
    row = conn.execute("SELECT adapt_quality FROM tvs WHERE id = ?", (tv_id,)).fetchone()
    return row[0] if row is not None else None


def set_adapt_quality(conn: sqlite3.Connection, tv_id: int, step: str | None) -> None:
    with conn:
        conn.execute("UPDATE tvs SET adapt_quality = ? WHERE id = ?", (step, tv_id))


def mark_hevc_off(conn: sqlite3.Connection, tv_id: int, user_agent: str) -> None:
    """Remember that HEVC failed on the TV as *user_agent* names it. A TV that names none keeps
    the mark it has, and one without a mark is not given a blank one that would match nothing."""
    if not user_agent:
        return
    with conn:
        conn.execute("UPDATE tvs SET hevc_off_ua = ? WHERE id = ?", (user_agent, tv_id))


def hevc_allowed(conn: sqlite3.Connection, tv_id: int, user_agent: str) -> bool:
    """Whether HEVC may be offered to the TV running as *user_agent*; a changed one forgets the
    failure, the TV having been updated."""
    row = conn.execute("SELECT hevc_off_ua FROM tvs WHERE id = ?", (tv_id,)).fetchone()
    if row is None or row[0] is None:
        return True
    if row[0] == user_agent or not user_agent:
        return False
    with conn:
        conn.execute("UPDATE tvs SET hevc_off_ua = NULL WHERE id = ?", (tv_id,))
    return True


def set_viewer(conn: sqlite3.Connection, tv: Tv, user_id: int) -> bool:
    """Choose *user_id* on *tv*; False where they are not one of its people, or it is no longer the
    TV it was."""
    with conn:
        chosen = conn.execute(
            "UPDATE tvs SET viewer_id = ?1, viewer_gone = 0 WHERE id = ?2 AND token_hash IS ?3"
            " AND EXISTS (SELECT 1 FROM tv_people p WHERE p.tv_id = ?2 AND p.user_id = ?1)",
            (user_id, tv.id, tv.token_hash),
        )
    return chosen.rowcount > 0


def shares_a_tv(conn: sqlite3.Connection, username: str, user_id: int) -> bool:
    """Whether *username* and the person *user_id* are paired with one TV."""
    row = conn.execute(
        "SELECT 1 FROM tv_people mine JOIN admin_users u ON u.id = mine.user_id"
        " JOIN tv_people theirs ON theirs.tv_id = mine.tv_id"
        f" JOIN tvs ON tvs.id = mine.tv_id AND {_PAIRED}"
        " WHERE u.username = ? AND theirs.user_id = ?",
        (username, user_id),
    ).fetchone()
    return row is not None


def owned(conn: sqlite3.Connection, username: str) -> list[Tv]:
    """The TVs paired with *username*, each as theirs."""
    rows = conn.execute(
        f"{_SELECT} JOIN tv_people p ON p.tv_id = tvs.id"
        f" JOIN admin_users me ON me.id = p.user_id WHERE me.username = ? AND {_PAIRED}"
        " ORDER BY tvs.id",
        (username,),
    )
    return [Tv(**dict(row)) for row in rows]


def every(conn: sqlite3.Connection) -> list[Tv]:
    return [Tv(**dict(row)) for row in conn.execute(f"{_SELECT} WHERE {_PAIRED} ORDER BY tvs.id")]


def has_session(conn: sqlite3.Connection, username: str, session_hash: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM admin_sessions WHERE token_hash = ? AND username = ?",
        (session_hash, username),
    ).fetchone()
    return row is not None


def _which(name: str, owner: str | None) -> dict[str, object]:
    """A TV and whose it is, by the names the history shows as they stand."""
    return {"device": name, "user": owner} if owner is not None else {"device": name}


def pair(
    conn: sqlite3.Connection,
    *,
    username: str,
    session_hash: str,
    token_hash: str,
    name: str | None,
    again: Tv | None,
    ip: str,
    now: datetime,
) -> Tv | None:
    """Pair the TV with *username*: a new one under the token, or *again*, the TV's row where it was
    paired before.

    A TV paired with this person alone is paired anew under the token, so that nothing begun before
    reaches it. One that others are paired with keeps its token and what plays on it, and the person
    joins them. None is returned, and nothing changed, where *again* is no longer the TV's row as it
    stands. Raises ``SessionEnded`` unless the session is still the person's when it is stored.
    """
    at = now.isoformat()
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        if not has_session(conn, username, session_hash):
            raise SessionEnded("the session has ended")
        user = conn.execute(
            "SELECT id FROM admin_users WHERE username = ? AND must_change_password = 0",
            (username,),
        ).fetchone()
        if user is None:
            return None
        before = people(conn, again.id) if again is not None else []
        joined = bool(before) and username not in before
        if username not in before:
            (held,) = conn.execute(
                "SELECT COUNT(*) FROM tv_people WHERE user_id = ?", (user["id"],)
            ).fetchone()
            if held >= MAX_TVS_PER_PERSON:
                raise TooManyTvs("the person has too many TVs")
        if again is None:
            called = name or _DEFAULT_NAME
            tv_id = conn.execute(
                "INSERT INTO tvs (owner_id, kind, name, token_hash, created_at, last_seen_at)"
                " VALUES (?, 'page', ?, ?, ?, ?)",
                (user["id"], called, token_hash, at, at),
            ).lastrowid
        else:
            # The others' name for it stays.
            called, tv_id = again.name if joined else name or again.name, again.id
            kept = again.token_hash if before != [username] else token_hash
            changed = conn.execute(
                "UPDATE tvs SET name = ?, token_hash = ?, last_seen_at = ?"
                " WHERE id = ? AND token_hash = ?",
                (called, kept, at, tv_id, again.token_hash),
            )
            if changed.rowcount == 0:
                return None
        conn.execute(
            "INSERT OR IGNORE INTO tv_people (tv_id, user_id, paired_at) VALUES (?, ?, ?)",
            (tv_id, user["id"], at),
        )
        security_event_or_raise(
            conn,
            event="tv.joined" if joined else "tv.paired",
            actor=username,
            ip=ip,
            detail=_which(called, username),
        )
        # Where this fails, nothing is stored.
        return find(conn, tv_id or 0)


def rename(conn: sqlite3.Connection, tv: Tv, name: str, *, username: str) -> bool:
    """Name *tv*; False where it is another person's by now, and *username* no admin or its owner."""
    with conn:
        named = conn.execute(
            "UPDATE tvs SET name = ?1 WHERE id = ?2 AND owner_id IS ?3 AND EXISTS ("
            "SELECT 1 FROM admin_users u WHERE u.username = ?4"
            " AND (u.role = 'admin' OR EXISTS (SELECT 1 FROM tv_people p"
            " WHERE p.tv_id = tvs.id AND p.user_id = u.id)))",
            (name, tv.id, tv.owner_id, username),
        )
    return named.rowcount > 0


def remove(conn: sqlite3.Connection, tv: Tv, *, actor: str, ip: str) -> bool:
    """Unpair *tv*; False where it was unpaired or paired anew meanwhile."""
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        gone = conn.execute(
            "DELETE FROM tvs WHERE id = ? AND token_hash IS ?", (tv.id, tv.token_hash)
        )
        if gone.rowcount:
            security_event_or_raise(
                conn, event="tv.unpaired", actor=actor, ip=ip, detail=_which(tv.name, tv.owner)
            )
    return gone.rowcount > 0


LeaveOutcome = Literal["left", "last", "not_member"]


def leave(conn: sqlite3.Connection, tv: Tv, username: str, *, actor: str, ip: str) -> LeaveOutcome:
    """Unpair *tv* from *username* alone, where others are paired with it too.

    Returns "left" where they were removed and others remain, "last" where they were its
    only person (nothing changed), and "not_member" where they are not paired with it or it
    is no longer the TV it was. The membership check and removal share one write lock, so
    two people leaving at once cannot both be told the other is still there.
    """
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        user = conn.execute(
            "SELECT p.user_id FROM tv_people p JOIN admin_users u ON u.id = p.user_id"
            " JOIN tvs ON tvs.id = p.tv_id WHERE p.tv_id = ? AND u.username = ?"
            " AND tvs.token_hash IS ?",
            (tv.id, username, tv.token_hash),
        ).fetchone()
        if user is None:
            return "not_member"
        if len(people(conn, tv.id)) < 2:
            return "last"
        conn.execute(
            "DELETE FROM tv_people WHERE tv_id = ? AND user_id = ?", (tv.id, user["user_id"])
        )
        conn.execute(
            "UPDATE tvs SET owner_id = (SELECT p.user_id FROM tv_people p WHERE p.tv_id = tvs.id"
            " ORDER BY p.paired_at, p.user_id LIMIT 1) WHERE id = ? AND owner_id = ?",
            (tv.id, user["user_id"]),
        )
        security_event_or_raise(
            conn, event="tv.left", actor=actor, ip=ip, detail=_which(tv.name, username)
        )
    return "left"


def set_resume_play(
    conn: sqlite3.Connection, token_hash: str, play_id: str, state: Mapping[str, Any]
) -> None:
    """Note *play_id*, as *state* tells of it, as what the TV holding the token may go on with
    after a restart."""
    with conn:
        conn.execute(
            "UPDATE tvs SET resume_play_id = ?, resume_state = ? WHERE token_hash = ?",
            (play_id, json.dumps(state), token_hash),
        )


def put_back_resume_play(
    conn: sqlite3.Connection,
    token_hash: str,
    begun_id: str,
    play_id: str,
    state: Mapping[str, Any],
) -> None:
    """Note *play_id* again as what the TV may go on with, unless a play other than *begun_id*
    has been begun since."""
    with conn:
        conn.execute(
            "UPDATE tvs SET resume_play_id = ?, resume_state = ?"
            " WHERE token_hash = ? AND resume_play_id = ?",
            (play_id, json.dumps(state), token_hash, begun_id),
        )


def note_resume(
    conn: sqlite3.Connection, token_hash: str, play_id: str, state: Mapping[str, Any]
) -> None:
    """Keep *state* as where *play_id* got to, unless another play has been begun or it ended."""
    with conn:
        conn.execute(
            "UPDATE tvs SET resume_state = ? WHERE token_hash = ? AND resume_play_id = ?",
            (json.dumps(state), token_hash, play_id),
        )


def end_resume_plays(conn: sqlite3.Connection, play_ids: Sequence[str]) -> None:
    """Forget the plays, which ended: no restart lets them go on."""
    if not play_ids:
        return
    with conn:
        conn.executemany(
            "UPDATE tvs SET resume_play_id = NULL, resume_state = NULL WHERE resume_play_id = ?",
            [(play_id,) for play_id in play_ids],
        )


def resume_state(conn: sqlite3.Connection, token_hash: str) -> dict[str, Any] | None:
    """What the TV holding the token last told of the play it may go on with after a restart."""
    row = conn.execute(
        "SELECT resume_play_id, resume_state FROM tvs WHERE token_hash = ?", (token_hash,)
    ).fetchone()
    if row is None or row[0] is None or row[1] is None:
        return None
    try:
        state = json.loads(row[1])
    except ValueError:
        return None
    return state if isinstance(state, dict) and state.get("play_id") == row[0] else None


def mark_seen(conn: sqlite3.Connection, tv_id: int, now: datetime) -> None:
    with conn:
        conn.execute("UPDATE tvs SET last_seen_at = ? WHERE id = ?", (now.isoformat(), tv_id))
