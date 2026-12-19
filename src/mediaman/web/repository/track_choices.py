"""Each person's audio and subtitle languages, what they chose for a show or movie, the
languages the library's tracks are in, whether their TV skips intros and credits, and whether
the player reduces loud sounds for them."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass

from mediaman.domain.tv.cast.tracks import LANGUAGES, Remembered, Track
from mediaman.shared.time import now_iso

#: A person's choices kept, the latest first; older ones go back to the defaults.
MAX_CHOICES_PER_PERSON = 500


@dataclass(frozen=True)
class Defaults:
    #: An ISO 639 code, or None for the track Plex has selected.
    audio_lang: str | None = None
    #: An ISO 639 code; None for only the forced ones in the audio's language; "off" for none.
    subtitle_lang: str | None = None


def get_defaults(conn: sqlite3.Connection, username: str) -> Defaults:
    row = conn.execute(
        "SELECT audio_lang, subtitle_lang FROM admin_users WHERE username = ?", (username,)
    ).fetchone()
    return Defaults() if row is None else Defaults(row["audio_lang"], row["subtitle_lang"])


def set_defaults(conn: sqlite3.Connection, username: str, defaults: Defaults) -> None:
    with conn:
        conn.execute(
            "UPDATE admin_users SET audio_lang = ?, subtitle_lang = ? WHERE username = ?",
            (defaults.audio_lang, defaults.subtitle_lang, username),
        )


def skips_on_tv(conn: sqlite3.Connection, username: str) -> bool:
    row = conn.execute(
        "SELECT tv_auto_skip FROM admin_users WHERE username = ?", (username,)
    ).fetchone()
    return row is None or bool(row["tv_auto_skip"])


def set_skips_on_tv(conn: sqlite3.Connection, username: str, on: bool) -> None:
    with conn:
        conn.execute(
            "UPDATE admin_users SET tv_auto_skip = ? WHERE username = ?", (int(on), username)
        )


def reduces_loud(conn: sqlite3.Connection, username: str) -> bool:
    row = conn.execute(
        "SELECT reduce_loud FROM admin_users WHERE username = ?", (username,)
    ).fetchone()
    return row is not None and bool(row["reduce_loud"])


def set_reduces_loud(conn: sqlite3.Connection, username: str, on: bool) -> None:
    with conn:
        conn.execute(
            "UPDATE admin_users SET reduce_loud = ? WHERE username = ?", (int(on), username)
        )


def get_choice(conn: sqlite3.Connection, username: str, title_key: str) -> Remembered | None:
    row = conn.execute(
        "SELECT c.* FROM user_track_choices c JOIN admin_users u ON u.id = c.user_id"
        " WHERE u.username = ? AND c.title_key = ?",
        (username, title_key),
    ).fetchone()
    if row is None:
        return None
    return Remembered(
        rating_key=row["rating_key"],
        audio_id=row["audio_stream_id"],
        audio_lang=row["audio_lang"],
        subtitle=row["subtitle"],
        subtitle_id=row["subtitle_stream_id"],
        subtitle_lang=row["subtitle_lang"],
        subtitle_forced=bool(row["subtitle_forced"]),
        subtitle_hearing_impaired=bool(row["subtitle_hearing_impaired"]),
    )


def save_choice(
    conn: sqlite3.Connection, username: str, title_key: str, choice: Remembered
) -> None:
    """Keep *choice* for the title; one with nothing chosen goes back to the defaults."""
    if choice.audio_id is None and choice.audio_lang is None and choice.subtitle is None:
        clear_choice(conn, username, title_key)
        return
    with conn:
        conn.execute(
            "INSERT INTO user_track_choices (user_id, title_key, rating_key, audio_stream_id,"
            " audio_lang, subtitle, subtitle_stream_id, subtitle_lang, subtitle_forced,"
            " subtitle_hearing_impaired, updated_at)"
            " SELECT id, :title, :key, :audio_id, :audio_lang, :subtitle, :subtitle_id,"
            " :subtitle_lang, :forced, :hi, :at FROM admin_users WHERE username = :user"
            " ON CONFLICT (user_id, title_key) DO UPDATE SET rating_key = excluded.rating_key,"
            " audio_stream_id = excluded.audio_stream_id, audio_lang = excluded.audio_lang,"
            " subtitle = excluded.subtitle, subtitle_stream_id = excluded.subtitle_stream_id,"
            " subtitle_lang = excluded.subtitle_lang, subtitle_forced = excluded.subtitle_forced,"
            " subtitle_hearing_impaired = excluded.subtitle_hearing_impaired,"
            " updated_at = excluded.updated_at",
            {
                "user": username,
                "title": title_key,
                "key": choice.rating_key,
                "audio_id": choice.audio_id,
                "audio_lang": choice.audio_lang,
                "subtitle": choice.subtitle,
                "subtitle_id": choice.subtitle_id,
                "subtitle_lang": choice.subtitle_lang,
                "forced": int(choice.subtitle_forced),
                "hi": int(choice.subtitle_hearing_impaired),
                "at": now_iso(),
            },
        )
        conn.execute(
            "DELETE FROM user_track_choices WHERE rowid IN (SELECT c.rowid FROM"
            " user_track_choices c JOIN admin_users u ON u.id = c.user_id WHERE u.username = ?"
            " ORDER BY c.updated_at DESC, c.rowid DESC LIMIT -1 OFFSET ?)",
            (username, MAX_CHOICES_PER_PERSON),
        )


def clear_choice(conn: sqlite3.Connection, username: str, title_key: str) -> None:
    with conn:
        conn.execute(
            "DELETE FROM user_track_choices WHERE title_key = ?"
            " AND user_id = (SELECT id FROM admin_users WHERE username = ?)",
            (title_key, username),
        )


def note_languages(conn: sqlite3.Connection, tracks: Iterable[Track]) -> None:
    """Keep the languages of *tracks* among those the library holds."""
    codes = {t["language"] for t in tracks if t["language"] in LANGUAGES}
    # At most one row a language, so all of them are few.
    known = {row[0] for row in conn.execute("SELECT code FROM track_languages").fetchall()}
    new = codes - known
    if not new:
        # Most starts: nothing to write.
        return
    with conn:
        conn.executemany(
            "INSERT OR IGNORE INTO track_languages (code, seen_at) VALUES (?, ?)",
            [(code, now_iso()) for code in sorted(new)],
        )


def library_languages(conn: sqlite3.Connection, username: str) -> list[str]:
    """The codes of the languages seen in the library's tracks and in *username*'s choices, in
    the order of ``LANGUAGES``."""
    rows = conn.execute(
        "SELECT code FROM track_languages UNION SELECT c.audio_lang FROM user_track_choices c"
        " JOIN admin_users u ON u.id = c.user_id WHERE u.username = :user"
        " UNION SELECT c.subtitle_lang FROM user_track_choices c"
        " JOIN admin_users u ON u.id = c.user_id WHERE u.username = :user",
        {"user": username},
    ).fetchall()
    found = {row[0] for row in rows}
    return [code for code in LANGUAGES if code in found]


def recent_subtitle_languages(conn: sqlite3.Connection, username: str, limit: int = 4) -> list[str]:
    """The languages of the subtitles *username* chose last, the latest first."""
    rows = conn.execute(
        "SELECT c.subtitle_lang FROM user_track_choices c JOIN admin_users u ON u.id = c.user_id"
        " WHERE u.username = ? AND c.subtitle = 'on' AND c.subtitle_lang IS NOT NULL"
        " GROUP BY c.subtitle_lang ORDER BY MAX(c.updated_at) DESC LIMIT ?",
        (username, limit),
    ).fetchall()
    return [row[0] for row in rows if row[0] in LANGUAGES]


# UNION, not UNION ALL: a person counts once for a language, however many titles they chose it on.
_HOUSEHOLD = {
    "audio": "SELECT lang FROM (SELECT id AS person, audio_lang AS lang FROM admin_users"
    " UNION SELECT user_id, audio_lang FROM user_track_choices)"
    " WHERE lang IS NOT NULL GROUP BY lang ORDER BY COUNT(*) DESC, lang LIMIT ?",
    "subtitle": "SELECT lang FROM (SELECT id AS person, subtitle_lang AS lang FROM admin_users"
    " UNION SELECT user_id, subtitle_lang FROM user_track_choices WHERE subtitle = 'on')"
    " WHERE lang IS NOT NULL AND lang != 'off' GROUP BY lang ORDER BY COUNT(*) DESC, lang LIMIT ?",
}


def household_languages(conn: sqlite3.Connection, kind: str, limit: int = 4) -> list[str]:
    """The *kind* ("audio" or "subtitle") languages set or chosen by the most people here,
    the commonest first."""
    rows = conn.execute(_HOUSEHOLD[kind], (limit,)).fetchall()
    return [row[0] for row in rows if row[0] in LANGUAGES]
