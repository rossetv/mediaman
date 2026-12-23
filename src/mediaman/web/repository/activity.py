"""What was done over the last 30 days, for Activity: facts alone, each told once it is over.

An admin is told what came in, was replaced, was removed or could not be got, and who asked for
what. Anyone else is told the same of what they asked for, and what they themselves watched,
kept and took away.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta, tzinfo

from mediaman.domain.downloads.requested import TO_COME
from mediaman.domain.engine.api import Event, EventKind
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
}
_KEEPS = _FILTER_MAP["kept"]
_SEASON_ID = re.compile(r"(?:tmdb|tvdb):\d+:s(\d+)")
#: The season of a search that gave up, in the name the engine gives it.
_SEARCH_SEASON = re.compile(r"^search-tv-\d+-s(\d+)$")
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
            season = int(of[1]) if of else row["season"]
            what = _DEEDS.get(row["action"], "kept")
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
    """How the engine's downloads ended: only what is in the library has come in. Anyone but an
    admin is told of what their own asks were for, and nothing where that is not certain."""
    # Imported here: a server with downloads off loads none of the engine's own code.
    from mediaman.domain.engine.live.events import read_events

    asks = None if viewer.is_admin else _asks(conn, viewer)
    if asks is not None and not asks:
        return
    # An ask that an earlier download ended is not still open for a later one.
    start = since if asks is None else min(since, *(a.at for of in asks.values() for a in of))
    for event in read_events(conn, since=start, kinds=_ENDS):
        seasons: dict[int, frozenset[int]] = {}
        for ref in event.episodes:
            seasons[ref.season] = seasons.get(ref.season, frozenset()) | {ref.number}
        if not seasons and (of := _SEARCH_SEASON.search(event.ref)):
            seasons = {int(of[1]): frozenset()}
        if asks is not None:
            took = [
                a.take(event, seasons) for a in asks.get((event.key.kind, event.key.tmdb_id), ())
            ]
            theirs = [part for part in took if part is not None]
            if not theirs:
                continue
            seasons = {}
            for part in theirs:
                for season, episodes in part.items():
                    seasons[season] = seasons.get(season, frozenset()) | episodes
        if event.at >= since:
            what = "replaced" if event.replaced else _ENDS[event.kind]
            yield Fact(event.at, what, _clean(event.title), seasons=seasons)


@dataclass(slots=True)
class _Ask:
    """One ask of a person's, and what of it has had its outcome already."""

    at: datetime
    until: datetime | None
    #: Those of a show; ``TO_COME`` for the whole of it, none for an ask of another copy.
    seasons: frozenset[int]
    over: set[tuple[int, int | None]] = field(default_factory=set)

    def take(
        self, event: Event, seasons: dict[int, frozenset[int]]
    ) -> dict[int, frozenset[int]] | None:
        """The seasons and episodes of *event* that this ask was for, which are over with it; None
        where the event is not of this ask."""
        if event.at < self.at or (self.until is not None and event.at > self.until):
            return None
        if event.key.kind == "movie":
            # A better copy the engine fetches by itself is nobody's.
            if self.over or (event.replaced and self.seasons):
                return None
            self.over.add((0, None))
            return {}
        if event.replaced:
            return None
        took: dict[int, frozenset[int]] = {}
        for season, episodes in seasons.items():
            whole = TO_COME in self.seasons and season > 0
            if not (whole or season in self.seasons) or (season, None) in self.over:
                continue
            if event.kind is EventKind.GAVE_UP:
                self.over.add((season, None))
                took[season] = episodes
            elif new := frozenset(n for n in episodes if (season, n) not in self.over):
                self.over |= {(season, n) for n in new}
                took[season] = new
        return took or None


def _asks(conn: sqlite3.Connection, viewer: repo.Viewer) -> dict[tuple[str, int], list[_Ask]]:
    out: dict[tuple[str, int], list[_Ask]] = {}
    for kind, tmdb_id, seasons, asked, ended in conn.execute(
        "SELECT media_type, tmdb_id, seasons, asked_at, ended_at FROM asks WHERE user_id = ?",
        (viewer.user_id,),
    ):
        if at := parse_iso_utc(asked):
            ask = _Ask(at, parse_iso_utc(ended), frozenset(json.loads(seasons)))
            out.setdefault((kind, tmdb_id), []).append(ask)
    return out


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
