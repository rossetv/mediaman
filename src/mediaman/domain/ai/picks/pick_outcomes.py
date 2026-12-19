"""What one person did with their own picks: opened, asked for, played, rated or left.

Only the opening is recorded for this; the rest is read from what the person did with the
same title after it was picked. Every read takes one person and reads only their rows.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime

from mediaman.domain.ai.picks.plays import PlayedTitle, person_plays
from mediaman.domain.library.activity.last_active import mark_active
from mediaman.shared.time import parse_iso_strict_utc

_LEVEL_WORDS = {-2: "strong no", -1: "not for me", 1: "likes it", 2: "loves it"}


def record_open(conn: sqlite3.Connection, username: str, pick_id: int, now: datetime) -> bool:
    """Note that *username* opened their pick *pick_id*, the first time only, which is use of
    mediaman each time; False when the pick is not theirs."""
    with conn:
        conn.execute(
            "INSERT OR IGNORE INTO user_pick_opens (pick_id, opened_at)"
            " SELECT id, ? FROM user_picks WHERE id = ? AND username = ?",
            (now.isoformat(), pick_id, username),
        )
    owned = conn.execute(
        "SELECT 1 FROM user_picks WHERE id = ? AND username = ?", (pick_id, username)
    ).fetchone()
    if owned is None:
        return False
    mark_active(conn, username, now)
    return True


@dataclass(frozen=True, slots=True)
class PickOutcome:
    title: str
    media_type: str
    tmdb_id: int | None
    picked_at: str
    opened: bool = False
    asked: bool = False
    played: bool = False
    #: "finished", "watched again" or "left part way" as far as known, else "".
    course: str = ""
    #: The person's rating after the pick, -2 to 2; None when they gave none.
    level: int | None = None
    dismissed: bool = False

    @property
    def words(self) -> str:
        """What happened, as the model is told it."""
        done: list[str] = []
        if self.level is not None:
            done.append(f"rated it “{_LEVEL_WORDS[self.level]}” after we suggested it")
        if self.played:
            done.append(f"played it, {self.course}" if self.course else "played it")
        if self.asked:
            done.append("asked to download it")
        if self.dismissed:
            done.append("took it off Continue watching, perhaps only tidying up")
        if not done:
            return "opened it but never added it" if self.opened else "left it untouched"
        if self.opened and not self.asked and not self.played:
            done.append("opened it")
        return "; ".join(done)


def _at(value: str | None) -> datetime | None:
    return parse_iso_strict_utc(value) if value else None


def _after(when: str | None, since: datetime) -> bool:
    at = _at(when)
    return at is not None and at >= since


def dismissed_titles(
    conn: sqlite3.Connection, username: str
) -> list[tuple[str, int | None, str, str]]:
    """(media type, TMDB id, title, when) of what *username* took off Continue watching."""
    rows = conn.execute(
        "SELECT d.dismissed_at, m.title AS movie_title, m.tmdb_id AS movie_tmdb,"
        " (SELECT MAX(COALESCE(show_title, title)) FROM media_items"
        "   WHERE show_rating_key = d.title_key) AS show_title,"
        " (SELECT MAX(tmdb_id) FROM media_items WHERE show_rating_key = d.title_key) AS show_tmdb"
        " FROM watch_dismissed d"
        " LEFT JOIN media_items m ON m.id = d.title_key AND m.media_type = 'movie'"
        " WHERE d.username = ? ORDER BY d.dismissed_at DESC",
        (username,),
    ).fetchall()
    found: list[tuple[str, int | None, str, str]] = []
    for row in rows:
        if row["movie_title"]:
            found.append(("movie", row["movie_tmdb"], row["movie_title"], row["dismissed_at"]))
        elif row["show_title"]:
            found.append(("tv", row["show_tmdb"], row["show_title"], row["dismissed_at"]))
    return found


def pick_outcomes(
    conn: sqlite3.Connection, username: str, plays: list[PlayedTitle] | None = None
) -> list[PickOutcome]:
    """Each title ever picked for *username* that is still held, once, the newest first, with
    what they did with it after it was first picked. *plays* saves reading their plays again."""
    picks = conn.execute(
        "SELECT p.title, p.media_type, p.tmdb_id, MIN(p.created_at) AS picked_at,"
        " MAX(p.downloaded_at IS NOT NULL) AS downloaded,"
        " MAX(o.pick_id IS NOT NULL) AS opened"
        " FROM user_picks p LEFT JOIN user_pick_opens o ON o.pick_id = p.id"
        " WHERE p.username = ?"
        " GROUP BY p.media_type, COALESCE(p.tmdb_id, p.title) ORDER BY picked_at DESC",
        (username,),
    ).fetchall()
    if not picks:
        return []
    user = conn.execute("SELECT id FROM admin_users WHERE username = ?", (username,)).fetchone()
    user_id = user["id"] if user else -1
    plays = person_plays(conn, username) if plays is None else plays
    played = {(p.kind, p.tmdb_id): p for p in plays if p.tmdb_id}
    ratings = {
        (r["media_type"], r["tmdb_id"]): (r["level"], r["updated_at"])
        for r in conn.execute(
            "SELECT media_type, tmdb_id, level, updated_at FROM user_ratings WHERE user_id = ?",
            (user_id,),
        )
    }
    request_times: dict[tuple[str, int], list[str]] = {}
    for r in conn.execute(
        "SELECT media_type, tmdb_id, requested_at FROM user_download_requests WHERE user_id = ?",
        (user_id,),
    ):
        request_times.setdefault((r["media_type"], r["tmdb_id"]), []).append(r["requested_at"])
    dismissed: dict[tuple[str, int], str] = {}
    for kind, tmdb_id, _, at in dismissed_titles(conn, username):
        if tmdb_id:
            dismissed.setdefault((kind, tmdb_id), at)

    outcomes: list[PickOutcome] = []
    for pick in picks:
        since = _at(pick["picked_at"])
        if since is None:
            continue
        key = (pick["media_type"], pick["tmdb_id"])
        play = played.get(key) if pick["tmdb_id"] else None
        was_played = play is not None and _after(play.last_played, since)
        rating = ratings.get(key)
        course = play.note if play is not None and was_played else ""
        outcomes.append(
            PickOutcome(
                title=pick["title"],
                media_type=pick["media_type"],
                tmdb_id=pick["tmdb_id"],
                picked_at=pick["picked_at"],
                opened=bool(pick["opened"]),
                asked=bool(pick["downloaded"])
                or any(_after(at, since) for at in request_times.get(key, ())),
                played=was_played,
                course=course
                if course in ("finished", "watched again") or course.startswith("left")
                else "",
                level=rating[0] if rating and _after(rating[1], since) else None,
                dismissed=_after(dismissed.get(key), since),
            )
        )
    return outcomes
