"""What was done over the last 30 days, for Activity: facts alone, each told once it is over.

An admin is told what came in, was replaced, was removed, could not be got or was put right in
Plex, and who asked for what. Anyone else is told the same of what they asked for, and what they themselves watched,
kept and took away.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta, tzinfo

from mediaman.domain.engine.api import EventKind
from mediaman.domain.library.scanner.repository.audit import _FILTER_MAP
from mediaman.shared.format import format_bytes
from mediaman.shared.time import parse_iso_utc
from mediaman.web.history_text import event_title, hide_emails, redact_text, scrub_control
from mediaman.web.repository import history as repo

KEPT_FOR = timedelta(days=30)

_ENDS = {EventKind.IMPORTED: "came_in", EventKind.GAVE_UP: "not_got"}
_DEEDS = {
    "downloaded": "asked",
    "re_downloaded": "asked",
    "download_cancelled": "cancelled",
    "deleted": "removed",
    "evicted": "removed",
    "plex_match_mended": "mended",
}
_KEEPS = _FILTER_MAP["kept"]
_SEASON_ID = re.compile(r"(?:tmdb|tvdb):\d+:s(\d+)")
#: The TMDB id the audit log has of a film, in an event's text, and of a title fetched again.
_FILM_ID = re.compile(r"\[tmdb:(\d+)\]")
_TITLE_ID = re.compile(r"tmdb:(\d+)")
_ANOTHER_COPY = "Asked for a copy of "

#: The words before and after the title, where somebody did it and where mediaman did.
_WORDS: dict[str, tuple[tuple[str, str], tuple[str, str]]] = {
    "came_in": (("", "came in"), ("", "came in")),
    "replaced": (("A new copy of", "replaced the old one"),) * 2,
    "not_got": (("No working copy of", "was found"),) * 2,
    "asked": (("{who} asked for", ""), ("", "was asked for")),
    "another": (("{who} asked for another copy of", ""), ("Another copy of", "was asked for")),
    "cancelled": (("{who} cancelled", ""), ("", "was cancelled")),
    "removed": (("{who} removed", ""), ("", "was removed")),
    "kept": (("{who} kept", ""), ("", "was kept")),
    "mended": (("Plex had", "under another title. Put right."),) * 2,
    "watched": (("{who} watched", ""),) * 2,
    "started": (("{who} started", ""),) * 2,
}


@dataclass(frozen=True, slots=True)
class Fact:
    at: datetime
    #: A key of ``_WORDS``.
    what: str
    title: str
    #: Who did it; empty where mediaman did.
    who: str = ""
    #: The seasons it is of, each with its episodes; with none, the season as a whole.
    seasons: dict[int, frozenset[int]] = field(default_factory=dict)
    to_make_room: bool = False
    freed_bytes: int = 0


@dataclass(frozen=True, slots=True)
class Line:
    at: datetime
    what: str
    before: str
    title: str
    after: str
    #: Which part of the title, and what else is worth a word; may be empty.
    more: str


@dataclass(frozen=True, slots=True)
class Day:
    name: str
    lines: list[Line]


def days(conn: sqlite3.Connection, viewer: repo.Viewer, now: datetime, zone: tzinfo) -> list[Day]:
    """What *viewer* is told, the newest first, by the days of *zone*."""
    since = now - KEPT_FOR
    facts = [*_deeds(conn, viewer, since), *_ended(conn, viewer, since)]
    if not viewer.is_admin:
        facts += _watched(conn, viewer, since)
    out: list[Day] = []
    today = now.astimezone(zone).date()
    for fact in _joined(facts, zone):
        at = fact.at.astimezone(zone)
        ago = (today - at.date()).days
        name = {0: "Today", 1: "Yesterday"}.get(ago) or f"{at:%A} {at.day} {at:%B}"
        if not out or out[-1].name != name:
            out.append(Day(name, []))
        out[-1].lines.append(_line(fact, at, viewer.username))
    return out


def _deeds(conn: sqlite3.Connection, viewer: repo.Viewer, since: datetime) -> Iterator[Fact]:
    """What was asked for, taken back, removed and, of one's own, kept."""
    actions = [*_DEEDS] if viewer.is_admin else [*_DEEDS, *_KEEPS]
    for where in repo.scopes(viewer):
        where.add(f"al.action IN ({','.join('?' * len(actions))})", *actions)
        where.add("al.created_at >= ?", since.astimezone(UTC).isoformat())
        # rationale: *where* is made of fixed fragments; every value is bound
        rows = conn.execute(  # nosec B608
            "SELECT al.created_at, al.action, al.media_item_id, al.detail, al.actor,"
            " al.space_reclaimed_bytes AS freed,"
            " COALESCE(NULLIF(TRIM(dm.title), ''), NULLIF(TRIM(mi.title), ''),"
            " NULLIF(TRIM(ks.show_title), '')) AS title,"
            " COALESCE(dm.season_number, mi.season_number) AS season"
            " FROM audit_log al LEFT JOIN deleted_media dm ON dm.audit_id = al.id"
            " LEFT JOIN media_items mi ON mi.id = al.media_item_id"
            " LEFT JOIN kept_shows ks ON ks.show_rating_key = al.media_item_id"
            f" WHERE {where} ORDER BY al.id",
            where.params,
        )
        for row in rows:
            at = parse_iso_utc(row["created_at"])
            title = row["title"] or event_title(row["action"], row["media_item_id"], row["detail"])
            if at is None or not title:
                continue
            of = _SEASON_ID.fullmatch(row["media_item_id"])
            what = _DEEDS.get(row["action"], "kept")
            season = int(of[1]) if of else None if what == "mended" else row["season"]
            if what == "asked" and (row["detail"] or "").startswith(_ANOTHER_COPY):
                what = "another"
            yield Fact(
                at,
                what,
                _clean(title),
                _clean(row["actor"] or ""),
                {} if season is None else {season: frozenset()},
                to_make_room=row["action"] == "evicted",
                freed_bytes=(row["freed"] or 0) if what == "removed" else 0,
            )


def _ended(conn: sqlite3.Connection, viewer: repo.Viewer, since: datetime) -> Iterator[Fact]:
    """How the engine's downloads ended: only what is in the library has come in."""
    # Imported here: a server with downloads off loads none of the engine's own code.
    from mediaman.domain.engine.live.events import read_events

    asked = None if viewer.is_admin else _asked_at(conn, viewer)
    for event in read_events(conn, since=since, kinds=_ENDS):
        if asked is not None:
            first = asked.get((event.key.kind, event.key.tmdb_id))
            if first is None or event.at < first:
                continue
        seasons: dict[int, frozenset[int]] = {}
        for ref in event.episodes:
            seasons[ref.season] = seasons.get(ref.season, frozenset()) | {ref.number}
        what = "replaced" if event.replaced else _ENDS[event.kind]
        yield Fact(event.at, what, _clean(event.title), seasons=seasons)


def _asked_at(conn: sqlite3.Connection, viewer: repo.Viewer) -> dict[tuple[str, int], datetime]:
    """When *viewer* first asked for each title they did not take back, by the notes of asks, which
    stay when a request is done, and by what the audit log names with its TMDB id."""
    asks: list[tuple[str, int, str]] = [
        ("movie" if row[0] == "movie" else "tv", row[1], row[2])
        for row in conn.execute(
            "SELECT media_type, tmdb_id, requested_at FROM user_download_requests"
            " WHERE user_id = ? UNION ALL"
            " SELECT media_type, tmdb_id, created_at FROM download_notifications"
            # A name may have been another person's before.
            " WHERE username = ? AND tmdb_id IS NOT NULL AND created_at >= ?",
            (viewer.user_id, viewer.username, viewer.created_at),
        )
    ]
    for where in repo.scopes(viewer):
        where.add("al.action IN ('downloaded', 're_downloaded')")
        # rationale: *where* is made of fixed fragments; every value is bound
        for media_id, detail, when in conn.execute(  # nosec B608
            f"SELECT al.media_item_id, al.detail, al.created_at FROM audit_log al WHERE {where}",
            where.params,
        ).fetchall():
            if found := _FILM_ID.search(detail or ""):
                asks.append(("movie", int(found[1]), when))
            elif found := _TITLE_ID.fullmatch(media_id):
                # A film and a show can have one number: the name says which it is.
                kinds = conn.execute(
                    "SELECT DISTINCT title_kind FROM engine_events WHERE tmdb_id = ? AND title = ?",
                    (int(found[1]), event_title("re_downloaded", media_id, detail)),
                )
                asks += [(row[0], int(found[1]), when) for row in kinds]
    taken_back = {
        (row[0], row[1]): row[2]
        for row in conn.execute(
            "SELECT media_type, tmdb_id, cancelled_at FROM cancelled_requests WHERE user_id = ?",
            (viewer.user_id,),
        )
    }
    first: dict[tuple[str, int], datetime] = {}
    for kind, tmdb_id, when in asks:
        at = parse_iso_utc(when)
        gone = parse_iso_utc(taken_back.get((kind, tmdb_id)))
        if at is not None and (gone is None or at > gone):
            first[kind, tmdb_id] = min(at, first.get((kind, tmdb_id), at))
    return first


def _watched(conn: sqlite3.Connection, viewer: repo.Viewer, since: datetime) -> Iterator[Fact]:
    for play in repo.plays_since(conn, viewer, since):
        at = parse_iso_utc(play.created_at)
        if at is None:
            continue
        seasons: dict[int, frozenset[int]] = {}
        for part in play.parts:
            if part.season_number is not None:
                number = [] if part.episode_number is None else [part.episode_number]
                seen = seasons.get(part.season_number, frozenset())
                seasons[part.season_number] = seen.union(number)
        what = "watched" if play.finished else "started"
        yield Fact(at, what, _clean(play.title), viewer.username, seasons)


def _clean(text: str) -> str:
    return hide_emails(redact_text(scrub_control(text))).strip()


def _joined(facts: Iterable[Fact], zone: tzinfo) -> list[Fact]:
    """*facts*, the newest first, with what was done to one title on one day told once: a season
    comes in an episode at a time."""
    out: dict[tuple[object, ...], Fact] = {}
    for fact in sorted(facts, key=lambda f: f.at, reverse=True):
        day = fact.at.astimezone(zone).date()
        key = (day, fact.what, fact.title, fact.who, fact.to_make_room)
        newest = out.get(key)
        if newest is None:
            out[key] = fact
            continue
        both = dict(newest.seasons)
        for season, episodes in fact.seasons.items():
            both[season] = both.get(season, frozenset()) | episodes
        freed = newest.freed_bytes + fact.freed_bytes
        out[key] = replace(newest, seasons=both, freed_bytes=freed)
    return list(out.values())


def _line(fact: Fact, at: datetime, reader: str) -> Line:
    before, after = _WORDS[fact.what][0 if fact.who else 1]
    who = "You" if fact.who == reader else fact.who
    more = [
        _part(fact.seasons),
        "To make room" if fact.to_make_room else "",
        f"{format_bytes(fact.freed_bytes).replace('.0 ', ' ')} freed" if fact.freed_bytes else "",
    ]
    return Line(
        at,
        fact.what,
        before.replace("{who}", who),
        fact.title,
        after,
        " · ".join(part for part in more if part),
    )


def _part(seasons: dict[int, frozenset[int]]) -> str:
    """The seasons and episodes in words: "Season 2, episodes 1 to 8", "Seasons 1, 2 and 4"."""
    if len(seasons) == 1:
        ((season, episodes),) = seasons.items()
        name = f"Season {season}" if season else "Specials"
        if not episodes:
            return name
        return f"{name}, {'episode' if len(episodes) == 1 else 'episodes'} {_numbers(episodes)}"
    return f"Seasons {_numbers(seasons)}" if seasons else ""


def _numbers(numbers: Iterable[int]) -> str:
    runs: list[list[int]] = []
    for n in sorted(numbers):
        if runs and n == runs[-1][-1] + 1:
            runs[-1].append(n)
        else:
            runs.append([n])
    said = [
        part
        for run in runs
        for part in ([f"{run[0]} to {run[-1]}"] if len(run) > 2 else map(str, run))
    ]
    return " and ".join(p for p in (", ".join(said[:-1]), said[-1]) if p)
