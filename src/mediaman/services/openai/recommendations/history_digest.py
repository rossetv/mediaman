"""One person's whole history made small enough to send: what their taste portrait is made from.

Every title they played is counted, grouped by how long ago; when there are too many to list,
the oldest are summed up by genre instead. Someone who keeps their history from the AI has
only the names of what they played or marked watched, its genres, and their own note sent.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from mediaman.core.time import parse_iso_strict_utc
from mediaman.services.openai.recommendations.pick_outcomes import dismissed_titles, pick_outcomes
from mediaman.services.openai.recommendations.plays import (
    PlayedTitle,
    marked_titles,
    person_plays,
)
from mediaman.services.openai.recommendations.prompts import sanitise_plex_string
from mediaman.services.openai.recommendations.taste import read_taste, recent_searches_at
from mediaman.services.watch_catalog import GENRES

#: The most the digest may hold, in bytes: about 12,000 tokens.
DIGEST_MAX_BYTES = 48_000
#: The most a person's own note may hold, in characters.
NOTE_MAX_LEN = 600

_LEVEL_WORDS = {-2: "strong no", -1: "not for me", 1: "likes it", 2: "loves it"}
_BUCKETS = (
    (timedelta(days=30), "Last 30 days"),
    (timedelta(days=182), "1 to 6 months ago"),
    (timedelta(days=730), "6 months to 2 years ago"),
    (None, "Over 2 years ago"),
)
# Each section but the plays is held to its share of the bytes; the plays have what is left.
_SECTION_BYTES = {
    # Room for a whole note in any script: a character is at most four bytes.
    "note": NOTE_MAX_LEN * 4 + 1,
    "previous": 4_000,
    "choices": 2_000,
    "ratings": 8_000,
    "outcomes": 4_000,
    "marked": 4_000,
    "dismissed": 2_000,
    "asked": 3_000,
    "searches": 1_500,
}
_SEARCHES = 20
_TOP_GENRES = 8


@dataclass(frozen=True, slots=True)
class Digest:
    """*text* is the block as sent; *fingerprint* is of what in it bears on taste, not of when
    it was read, so it changes only when the person does something."""

    text: str
    fingerprint: str
    with_history: bool
    #: Nothing played, rated or marked watched: no portrait can be made.
    empty: bool


def _clean(value: object, max_len: int = 120) -> str:
    return sanitise_plex_string(str(value or ""), max_len).strip()


def _take(lines: Iterable[str], budget: int) -> tuple[list[str], int]:
    """As many of *lines*, from the first, as fit whole in *budget* bytes; and how many did not."""
    taken: list[str] = []
    left = 0
    for line in lines:
        size = len(line.encode()) + 1
        if left or size > budget:
            left += 1
            continue
        budget -= size
        taken.append(line)
    return taken, left


def _genres(
    conn: sqlite3.Connection, titles: Iterable[tuple[str, int | None]]
) -> dict[tuple[str, int | None], list[str]]:
    """The genre names TMDB gives each (media type, TMDB id) of *titles* the library knows."""
    wanted = {(kind, tmdb_id) for kind, tmdb_id in titles if tmdb_id}
    found: dict[tuple[str, int | None], list[str]] = {}
    if not wanted:
        return found
    for row in conn.execute(
        "SELECT id_type, tmdb_id, details FROM title_meta"
        " WHERE details IS NOT NULL AND id_type IN ('movie', 'tv', 'tvdb')"
    ):
        key = ("movie" if row["id_type"] == "movie" else "tv", row["tmdb_id"])
        if key not in wanted or key in found:
            continue
        try:
            ids = json.loads(row["details"]).get("genres") or []
        except (ValueError, AttributeError):
            continue
        found[key] = [GENRES[g].name for g in ids if g in GENRES]
    return found


def _coarse(note: str) -> str:
    """How a play went, as the fingerprint keeps it: one more episode of a show is no news."""
    if not note.endswith(("episode", "episodes")):
        return note
    count = int(note.split()[-2]) if note.split()[-2].isdigit() else 0
    size = "few" if count <= 2 else "some" if count < 10 else "many"
    return f"left after {size}" if note.startswith("left") else size


def _bucket(last_played: str, now: datetime) -> int:
    at = parse_iso_strict_utc(last_played) if last_played else None
    age = now - at if at else None
    for n, (within, _) in enumerate(_BUCKETS):
        if within is None or (age is not None and age <= within):
            return n
    return len(_BUCKETS) - 1


def _played_lines(
    plays: Sequence[PlayedTitle],
    genres: dict[tuple[str, int | None], list[str]],
    may_send: bool,
    now: datetime,
    budget: int,
) -> list[str]:
    """The plays by how long ago, the newest group first; those that do not fit are summed up
    by genre, so no part of the history goes unseen."""
    groups: list[list[PlayedTitle]] = [[] for _ in _BUCKETS]
    for play in plays:
        groups[_bucket(play.last_played, now)].append(play)
    # The summing up of each group is kept room for before any of its titles.
    lines: list[str] = []
    for (_, heading), group in zip(_BUCKETS, groups, strict=True):
        if not group:
            continue
        lines.append(f"{heading} ({len(group)}):")
        budget -= len(lines[-1].encode()) + 80
        rows = []
        for p in group:
            row = f"- {_clean(p.title)} ({p.kind})"
            if may_send and p.note:
                row += f", {p.note}"
            named = genres.get((p.kind, p.tmdb_id))
            if named:
                row += f" [{', '.join(named[:3])}]"
            rows.append(row)
        taken, left = _take(rows, max(budget, 0))
        budget -= sum(len(r.encode()) + 1 for r in taken)
        lines.extend(taken)
        if left:
            tally = Counter(
                g for p in group[len(taken) :] for g in genres.get((p.kind, p.tmdb_id), ())
            )
            most = ", ".join(name for name, _ in tally.most_common(4))
            lines.append(f"- and {left} more" + (f", mostly {most}" if most else ""))
    return lines


def _section(heading: str, lines: Sequence[str], budget: int) -> str:
    taken, left = _take(lines, budget)
    if not taken:
        return ""
    more = f"\n- and {left} more" if left else ""
    return f"{heading}:\n" + "\n".join(taken) + more + "\n\n"


def _previous_lines(previous: dict[str, Any] | None) -> list[str]:
    if not previous:
        return []

    def key(style: dict[str, Any]) -> str:
        return f"[{_clean(style.get('key'), 40)}] " if style.get("key") else ""

    lines = [
        f"- {key(lane)}{_clean(lane.get('name'), 60)} ({lane.get('share')}%):"
        f" {_clean(lane.get('loves'), 300)}"
        for lane in previous.get("lanes") or []
    ]
    avoid = [_clean(a) for a in previous.get("avoid") or []]
    if avoid:
        lines.append(f"- Avoid: {'; '.join(avoid)}")
    offers = [f"{key(o)}{_clean(o.get('name'), 60)}" for o in previous.get("offers") or []]
    if offers:
        lines.append(f"- Offered to try: {'; '.join(offers)}")
    return lines


def has_history(conn: sqlite3.Connection, username: str) -> bool:
    """Whether *username* has played, rated or marked watched anything their digest tells: the
    digest of someone who has not is empty, and no portrait can be made of it."""
    plays = person_plays(conn, username)
    if plays or marked_titles(conn, username, plays):
        return True
    taste = read_taste(conn, username)
    return taste.may_send and any(r.title for r in taste.ratings)


def build_digest(
    conn: sqlite3.Connection,
    username: str,
    now: datetime,
    *,
    previous: dict[str, Any] | None = None,
    note: str | None = None,
    choices: Sequence[tuple[str, int]] = (),
) -> Digest:
    """What the model is told of *username* for their taste portrait, from their whole
    history, held to DIGEST_MAX_BYTES. *previous* is their last portrait, *note* what they
    added or corrected themselves and *choices* the styles they chose more (1) or less (-1) of,
    by name."""
    taste = read_taste(conn, username)
    may_send = taste.may_send
    plays = person_plays(conn, username)
    marked = marked_titles(conn, username, plays)
    genres = _genres(conn, [(p.kind, p.tmdb_id) for p in (*plays, *marked)])
    ratings = [r for r in taste.ratings if r.title] if may_send else []
    outcomes = pick_outcomes(conn, username, plays) if may_send else []
    dismissed = dismissed_titles(conn, username) if may_send else []
    asked = _asked(conn, username) if may_send else []
    user = conn.execute("SELECT id FROM admin_users WHERE username = ?", (username,)).fetchone()
    searches = (
        [p for p, _ in recent_searches_at(conn, user["id"], _SEARCHES)] if may_send and user else []
    )
    note = _clean(note, NOTE_MAX_LEN) if note else ""

    sections: list[str] = []
    if note:
        sections.append(_section("Their own note", [note], _SECTION_BYTES["note"]))
    chosen = [(_clean(name, 60), choice) for name, choice in choices]
    sections.append(
        _section(
            "Styles they asked for",
            [f"- {'More' if c > 0 else 'Less'} of: {name}" for name, c in chosen],
            _SECTION_BYTES["choices"],
        )
    )
    if previous and (may_send or not previous.get("with_history")):
        lines = _previous_lines(previous)
        sections.append(_section("Their last portrait", lines, _SECTION_BYTES["previous"]))
    films = sum(p.kind == "movie" for p in plays)
    tally = Counter(g for p in plays for g in genres.get((p.kind, p.tmdb_id), ()))
    total = sum(tally.values()) or 1
    overview = [f"- Played {len(plays)} titles: {films} films, {len(plays) - films} shows"]
    if tally:
        shares = ", ".join(
            f"{g} {round(100 * n / total)}%" for g, n in tally.most_common(_TOP_GENRES)
        )
        overview.append(f"- Genres of what they played: {shares}")
    sections.append(_section("Overview", overview, 1_000))
    sections.append(
        _section(
            "Ratings",
            [f"- {_clean(r.title)} ({r.media_type}): {_LEVEL_WORDS[r.level]}" for r in ratings],
            _SECTION_BYTES["ratings"],
        )
    )
    sections.append(
        _section(
            "What they did with earlier picks",
            [f"- {_clean(o.title)} ({o.media_type}): {o.words}" for o in outcomes],
            _SECTION_BYTES["outcomes"],
        )
    )
    sections.append(
        _section(
            "Marked watched, not played",
            [f"- {_clean(m.title)} ({m.kind})" for m in marked if m.title],
            _SECTION_BYTES["marked"],
        )
    )
    sections.append(
        _section(
            "Taken off Continue watching (often only tidying up)",
            [f"- {_clean(title)} ({kind})" for kind, _, title, _ in dismissed],
            _SECTION_BYTES["dismissed"],
        )
    )
    sections.append(
        _section(
            "Asked to download",
            [f"- {_clean(title)} ({kind})" for kind, title in asked],
            _SECTION_BYTES["asked"],
        )
    )
    sections.append(
        _section(
            "Recent searches", [f"- {_clean(s)}" for s in searches], _SECTION_BYTES["searches"]
        )
    )
    head = "".join(sections)
    budget = DIGEST_MAX_BYTES - len(head.encode()) - 100
    played = _played_lines(plays, genres, may_send, now, budget)
    body = head + ("Played, newest first:\n" + "\n".join(played) if played else "")

    facts = {
        "may_send": may_send,
        "note": note,
        "plays": sorted(
            [p.kind, p.title.casefold(), _coarse(p.note) if may_send else ""] for p in plays
        ),
        "marked": sorted([m.kind, m.title.casefold()] for m in marked),
        "ratings": sorted([r.media_type, r.tmdb_id, r.level] for r in ratings),
        "outcomes": sorted([o.media_type, o.title, o.words] for o in outcomes),
        "dismissed": sorted([kind, title] for kind, _, title, _ in dismissed),
        "asked": sorted([kind, title] for kind, title in asked),
    }
    if chosen:
        # Only when there are some, so a fingerprint made before choices existed still holds.
        facts["choices"] = sorted(chosen)
    fingerprint = hashlib.sha256(json.dumps(facts, sort_keys=True).encode()).hexdigest()
    return Digest(
        text=f"<BEGIN_PERSON_DATA>\n{body.rstrip()}\n<END_PERSON_DATA>",
        fingerprint=fingerprint,
        with_history=may_send,
        empty=not plays and not marked and not ratings,
    )


def _asked(conn: sqlite3.Connection, username: str) -> list[tuple[str, str]]:
    """(media type, title) of everything *username* asked to download, the newest first."""
    rows = conn.execute(
        "SELECT media_type, title FROM download_notifications"
        " WHERE username = ? AND title != '' GROUP BY media_type, title ORDER BY MAX(id) DESC",
        (username,),
    ).fetchall()
    return [("movie" if r["media_type"] == "movie" else "tv", r["title"]) for r in rows]
