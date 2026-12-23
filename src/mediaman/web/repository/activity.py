"""What was done over the last 30 days, for Activity: facts alone, each told once it is over.

An admin is told what came in, was replaced, was removed, could not be got or was put right in
Plex, and who asked for what. Anyone else is told the same of what they asked for, and what they
themselves watched, kept and took away, and which of their requests an admin cancelled.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta, tzinfo
from typing import NamedTuple

from mediaman.domain.downloads import cancelled
from mediaman.domain.downloads.requested import TO_COME
from mediaman.domain.engine.api import CHOICE_TAG, EventKind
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
    cancelled.CANCELLED: "cancelled",
    "copy_given_up": "given_up",
    "copy_chosen": "chose",
    "deleted": "removed",
    "evicted": "removed",
    "plex_match_mended": "mended",
}
_KEEPS = _FILTER_MAP["kept"]
_SEASON_ID = re.compile(r"(?:tmdb|tvdb):\d+:s(\d+)")
#: The season of a search that gave up, in the name the engine gives it.
_SEARCH_SEASON = re.compile(r"^search-tv-\d+-s(\d+)$")
_ANOTHER_COPY = "Asked for a copy of "
#: How long after a request's line in the log the request itself is noted, at most.
_NOTED_WITHIN = timedelta(minutes=1)

#: The words before and after the title, where somebody did it and where mediaman did.
_WORDS: dict[str, tuple[tuple[str, str], tuple[str, str]]] = {
    "came_in": (("", "came in"), ("", "came in")),
    "replaced": (("A new copy of", "replaced the old one"),) * 2,
    "not_got": (("No working copy of", "was found"),) * 2,
    "asked": (("{who} asked for", ""), ("", "was asked for")),
    "another": (("{who} asked for another copy of", ""), ("Another copy of", "was asked for")),
    "cancelled": (("{who} cancelled", ""), ("", "was cancelled")),
    "cancelled_copy": (("{who} cancelled a new copy of", ""),) * 2,
    "cancelled_yours": (("{who} cancelled your request for", ""),) * 2,
    "given_up": (("Stopped waiting for a copy of", ""),) * 2,
    "removed": (("{who} removed", ""), ("", "was removed")),
    "chose": (("{who} chose a copy of", ""), ("A copy was chosen of", "")),
    "chosen_bad": (("The chosen copy of", "was no good, so another was fetched"),) * 2,
    "chosen_failed": (("The chosen copy of", "was no good"),) * 2,
    "chosen_again": (("The chosen copy of", "didn’t arrive, so it was fetched again"),) * 2,
    "chosen_moved": (("The chosen copy of", "didn’t arrive, so another was fetched"),) * 2,
    "chosen_cut": (("The chosen copy of", "didn’t arrive"),) * 2,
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
    #: Why mediaman stopped waiting for a chosen copy.
    why: str = ""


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
        facts += [*_watched(conn, viewer, since), *_cancelled_of(conn, viewer, since)]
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
    actions, asks = [*_DEEDS], []
    if not viewer.is_admin:
        # Their own cancel is no news to them, and the copies chosen by hand are an admin's.
        hidden = (cancelled.CANCELLED, "copy_chosen", "copy_given_up")
        actions = [*(a for a in _DEEDS if a not in hidden), *_KEEPS]
        asks = [ask for of in _asks(conn, viewer).values() for ask in of]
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
            if what in ("asked", "another") and _taken_back(asks, at):
                continue
            detail = row["detail"] or ""
            if detail.startswith(cancelled.OF_A_COPY):
                what = "cancelled_copy"
            tag = CHOICE_TAG.search(detail) if what == "chose" else None
            release = ""
            if tag:
                release = detail[: tag.start()].partition("': ")[2].removesuffix(".")
                yield from _no_good(conn, tag["ref"], _clean(title), _clean(release))
            yield Fact(
                at,
                what,
                _clean(title),
                _clean(row["actor"] or ""),
                {} if season is None else {season: frozenset()},
                to_make_room=row["action"] == "evicted",
                freed_bytes=(row["freed"] or 0) if what == "removed" else 0,
                # The stored text ends in the reason, after the release's name.
                why=_clean(detail.rstrip(".").rpartition(". ")[2])
                if what == "given_up"
                else _clean(release),
            )


def _taken_back(asks: list[_Ask], at: datetime) -> bool:
    """Whether the request logged *at* was one its person has since taken back."""
    near = [ask for ask in asks if abs(ask.at - at) <= _NOTED_WITHIN]
    return bool(near) and min(near, key=lambda ask: abs(ask.at - at)).until is not None


def _cancelled_of(conn: sqlite3.Connection, viewer: repo.Viewer, since: datetime) -> Iterator[Fact]:
    """The requests of *viewer* that an admin cancelled, and has not brought back."""
    restored = [
        (row["id"], *row["media_item_id"].partition(":s")[::2])
        for row in conn.execute(
            "SELECT id, media_item_id FROM audit_log WHERE action = ?", (cancelled.RESTORED,)
        )
    ]
    for row in conn.execute(
        "SELECT id, created_at, media_item_id, detail, actor FROM audit_log"
        " WHERE action = ? AND media_item_id LIKE ? AND created_at >= ?"
        " AND julianday(created_at) >= julianday(?)",
        (
            cancelled.YOURS,
            f"{viewer.user_id}:%",
            since.astimezone(UTC).isoformat(),
            viewer.created_at,
        ),
    ):
        of, _, season = row["media_item_id"].partition(":")[2].partition(":s")
        at = parse_iso_utc(row["created_at"])
        title = event_title(cancelled.YOURS, row["media_item_id"], row["detail"])
        back = any(
            later > row["id"] and name == of and (not one or not season or one == season)
            for later, name, one in restored
        )
        if at is None or not title or back:
            continue
        seasons = {int(season): frozenset[int]()} if season else {}
        yield Fact(at, "cancelled_yours", _clean(title), _clean(row["actor"] or ""), seasons)


def _no_good(conn: sqlite3.Connection, ref: str, title: str, release: str) -> Iterator[Fact]:
    """That the copy chosen, downloaded as *ref*, failed, and what was fetched since; the same
    of each further try of that copy."""
    while ref:
        again = conn.execute(
            "SELECT value FROM engine_meta WHERE key = ?", (f"again:{ref}",)
        ).fetchone()
        # A choice that only waited has no grab: how it ended is told as given up.
        for at, reason, retrying, ours, error in conn.execute(
            "SELECT e.at, e.reason, e.retrying, g.our_fault, g.last_error"
            " FROM engine_events e JOIN engine_grabs g ON g.tracking_id = e.ref"
            " WHERE e.ref = ? AND e.kind = 'failed'",
            (ref,),
        ):
            # Imported here: a server with downloads off loads none of the engine's own code.
            from mediaman.domain.engine.failures import FORGIVEN_ONCE

            if when := parse_iso_utc(at):
                if again:
                    what = "chosen_again"
                elif ours or error in FORGIVEN_ONCE:
                    what = "chosen_moved" if retrying else "chosen_cut"
                else:
                    what = "chosen_bad" if retrying else "chosen_failed"
                yield Fact(when, what, title, why=f"{release}: {_clean(reason)}")
        ref = again[0] if again else ""


def _ended(conn: sqlite3.Connection, viewer: repo.Viewer, since: datetime) -> Iterator[Fact]:
    """How the engine's downloads ended: only what is in the library has come in. Anyone but an
    admin reads what came of a title and season they asked for, from their ask on, until they took
    it back; not a better copy fetched by itself of what they have read as come in."""
    # Imported here: a server with downloads off loads none of the engine's own code.
    from mediaman.domain.engine.live.events import read_events

    asks = None if viewer.is_admin else _asks(conn, viewer)
    if asks is not None and not asks:
        return
    # When what one asked for was last told to have come in.
    told: dict[tuple[str, int, int, int], datetime] = {}
    for event in read_events(conn, kinds=_ENDS):
        parts = {(ref.season, ref.number) for ref in event.episodes}
        if not parts:
            of = _SEARCH_SEASON.search(event.ref)
            parts = {(int(of[1]) if of else 0, 0)}
        film = event.key.kind == "movie"
        keys = {(event.key.kind, event.key.tmdb_id, *part) for part in parts}
        # A pack that replaced one file may have brought the others.
        better = event.replaced and (len(parts) == 1 or _only_replaced(conn, event.ref))
        if asks is not None:
            own = [
                ask
                for ask in asks.get((event.key.kind, event.key.tmdb_id), ())
                if ask.at <= event.at <= (ask.until or event.at)
                and (film or any(ask.names(season) for season, _ in parts))
            ]
            parts = {p for p in parts if film or any(ask.names(p[0]) for ask in own)}
            if not own:
                continue
            keys = {(event.key.kind, event.key.tmdb_id, *part) for part in parts}
            asked = max(ask.at for ask in own)
            if event.replaced and all(key in told and told[key] >= asked for key in keys):
                continue
            if event.kind is EventKind.IMPORTED:
                told.update(dict.fromkeys(keys, event.at))
        if event.at >= since:
            seasons: dict[int, frozenset[int]] = {}
            for season, number in () if film else sorted(parts):
                seasons[season] = seasons.get(season, frozenset()) | ({number} if number else set())
            what = "replaced" if better else _ENDS[event.kind]
            yield Fact(event.at, what, _clean(event.title), seasons=seasons)


def _only_replaced(conn: sqlite3.Connection, ref: str) -> bool:
    """Whether every new file imported for the grab *ref* took an old one's place."""
    # A step without a target only removes a further old file of another step's new one.
    row = conn.execute(
        "SELECT MIN(s.old_file_id IS NOT NULL) FROM engine_grabs g"
        " JOIN engine_import_steps s ON s.grab_id = g.id"
        " WHERE g.tracking_id = ? AND s.target_path IS NOT NULL",
        (ref,),
    ).fetchone()
    return bool(row[0])


class _Ask(NamedTuple):
    at: datetime
    until: datetime | None
    seasons: frozenset[int]

    def names(self, season: int) -> bool:
        return season in self.seasons or (TO_COME in self.seasons and season > 0)


def _asks(conn: sqlite3.Connection, viewer: repo.Viewer) -> dict[tuple[str, int], list[_Ask]]:
    out: dict[tuple[str, int], list[_Ask]] = {}
    for kind, tmdb_id, seasons, asked, taken_back in conn.execute(
        "SELECT media_type, tmdb_id, seasons, asked_at, ended_at FROM asks WHERE user_id = ?",
        (viewer.user_id,),
    ):
        if at := parse_iso_utc(asked):
            ask = _Ask(at, parse_iso_utc(taken_back), frozenset(json.loads(seasons)))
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
        key = (day, fact.what, fact.title, fact.who, fact.to_make_room, fact.why)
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
        fact.why,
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
    if len(seasons) > 3 or (len(seasons) > 1 and not all(seasons.values())):
        numbered = [season for season in seasons if season]
        named = f"season{'s' if len(numbered) > 1 else ''} {_numbers(numbered)}"
        return f"Specials and {named}" if 0 in seasons else named.capitalize()
    return "; ".join(_season(season, episodes) for season, episodes in sorted(seasons.items()))


def _season(season: int, episodes: frozenset[int]) -> str:
    name = f"Season {season}" if season else "Specials"
    if not episodes:
        return name
    return f"{name}, {'episode' if len(episodes) == 1 else 'episodes'} {_numbers(episodes)}"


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
