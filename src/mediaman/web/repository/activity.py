"""What came of the requests and downloads, for Activity: facts the audit log does not hold.

An admin is told what came in, was replaced or could not be got, and how the copies chosen by hand
fared. Anyone else is told the same of what they asked for, but for the chosen copies, and which of
their requests an admin cancelled. The engine keeps its events for 90 days, so these go back as far.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, tzinfo
from typing import TYPE_CHECKING, NamedTuple

from mediaman.domain.downloads import cancelled
from mediaman.domain.downloads.requested import TO_COME
from mediaman.domain.engine.api import CHOICE_TAG, EventKind
from mediaman.shared.time import parse_iso_utc
from mediaman.web.history_text import event_title, hide_emails, redact_text, scrub_control

if TYPE_CHECKING:
    from mediaman.web.repository.history import Viewer

_ENDS = {EventKind.IMPORTED: "came_in", EventKind.GAVE_UP: "not_got"}
#: The season of a search that gave up, in the name the engine gives it.
_SEARCH_SEASON = re.compile(r"^search-tv-\d+-s(\d+)$")

#: The words before and after the title.
WORDS: dict[str, tuple[str, str]] = {
    "came_in": ("", "came in"),
    "replaced": ("A new copy of", "replaced the old one"),
    "not_got": ("No working copy of", "was found"),
    "cancelled_yours": ("{who} cancelled your request for", ""),
    "chosen_bad": ("The chosen copy of", "was no good, so another was fetched"),
    "chosen_failed": ("The chosen copy of", "was no good"),
    "chosen_again": ("The chosen copy of", "didn’t arrive, so it was fetched again"),
    "chosen_moved": ("The chosen copy of", "didn’t arrive, so another was fetched"),
    "chosen_cut": ("The chosen copy of", "didn’t arrive"),
}


@dataclass(frozen=True, slots=True)
class Outcome:
    """One line: what became of one title on one day, told once."""

    #: Never an event's number or a play's ref.
    ref: str
    at: datetime
    #: A key of ``WORDS``.
    what: str
    title: str
    #: Who did it; empty where mediaman did.
    who: str = ""
    #: The seasons it is of, each with its episodes; with none, the season as a whole.
    seasons: dict[int, frozenset[int]] = field(default_factory=dict)
    why: str = ""
    #: The releases that came in and their qualities, the newest first.
    releases: tuple[str, ...] = ()
    qualities: tuple[str, ...] = ()

    @property
    def created_at(self) -> str:
        return self.at.astimezone(UTC).isoformat()

    @property
    def before(self) -> str:
        return WORDS[self.what][0].replace("{who}", self.who or "An admin")

    @property
    def after(self) -> str:
        return WORDS[self.what][1]

    @property
    def part(self) -> str:
        """The seasons and episodes in words; empty for a film."""
        return _part(self.seasons)


def outcomes(
    conn: sqlite3.Connection,
    viewer: Viewer,
    zone: tzinfo,
    since: datetime | None = None,
    until: datetime | None = None,
) -> list[Outcome]:
    """What *viewer* is told, the newest first, a title's facts of one day of *zone* as one.
    *since* is inclusive and *until* exclusive."""
    facts = [*_ended(conn, viewer)]
    facts += _chosen(conn) if viewer.is_admin else _cancelled_of(conn, viewer)
    return _joined(
        (f for f in facts if (not since or f.at >= since) and (not until or f.at < until)), zone
    )


def _chosen(conn: sqlite3.Connection) -> Iterator[Outcome]:
    """How each copy chosen by hand fared where it was no good or did not arrive."""
    for row in conn.execute(
        "SELECT media_item_id, detail FROM audit_log WHERE action = 'copy_chosen' ORDER BY id"
    ):
        detail = row["detail"] or ""
        title = event_title("copy_chosen", row["media_item_id"], detail)
        if title and (tag := CHOICE_TAG.search(detail)):
            release = detail[: tag.start()].partition("': ")[2].removesuffix(".")
            yield from _no_good(conn, tag["ref"], _clean(title), _clean(release))


def _cancelled_of(conn: sqlite3.Connection, viewer: Viewer) -> Iterator[Outcome]:
    """The requests of *viewer* that an admin cancelled, and has not brought back."""
    restored = [
        (row["id"], *row["media_item_id"].partition(":s")[::2])
        for row in conn.execute(
            "SELECT id, media_item_id FROM audit_log WHERE action = ?", (cancelled.RESTORED,)
        )
    ]
    for row in conn.execute(
        "SELECT id, created_at, media_item_id, detail, actor FROM audit_log"
        " WHERE action = ? AND media_item_id LIKE ?"
        " AND julianday(created_at) >= julianday(?)",
        (cancelled.YOURS, f"{viewer.user_id}:%", viewer.created_at),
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
        yield Outcome(
            f"c:{row['id']}",
            at,
            "cancelled_yours",
            _clean(title),
            _clean(row["actor"] or ""),
            seasons,
        )


def _no_good(conn: sqlite3.Connection, ref: str, title: str, release: str) -> Iterator[Outcome]:
    """That the copy chosen, downloaded as *ref*, failed, and what was fetched since; the same
    of each further try of that copy."""
    while ref:
        again = conn.execute(
            "SELECT value FROM engine_meta WHERE key = ?", (f"again:{ref}",)
        ).fetchone()
        # A choice that only waited has no grab: how it ended is told as given up.
        for seq, at, reason, retrying, ours, error in conn.execute(
            "SELECT e.id, e.at, e.reason, e.retrying, g.our_fault, g.last_error"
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
                yield Outcome(f"e:{seq}", when, what, title, why=f"{release}: {_clean(reason)}")
        ref = again[0] if again else ""


def _ended(conn: sqlite3.Connection, viewer: Viewer) -> Iterator[Outcome]:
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
        seasons: dict[int, frozenset[int]] = {}
        for season, number in () if film else sorted(parts):
            seasons[season] = seasons.get(season, frozenset()) | ({number} if number else set())
        yield Outcome(
            f"e:{event.seq}",
            event.at,
            "replaced" if better else _ENDS[event.kind],
            _clean(event.title),
            seasons=seasons,
            why=_clean(event.reason) if event.kind is EventKind.GAVE_UP and asks is None else "",
            releases=_said(event.release_name),
            qualities=_said(event.quality),
        )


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


def _asks(conn: sqlite3.Connection, viewer: Viewer) -> dict[tuple[str, int], list[_Ask]]:
    out: dict[tuple[str, int], list[_Ask]] = {}
    for kind, tmdb_id, seasons, asked, taken_back in conn.execute(
        "SELECT media_type, tmdb_id, seasons, asked_at, ended_at FROM asks WHERE user_id = ?",
        (viewer.user_id,),
    ):
        if at := parse_iso_utc(asked):
            ask = _Ask(at, parse_iso_utc(taken_back), frozenset(json.loads(seasons)))
            out.setdefault((kind, tmdb_id), []).append(ask)
    return out


def _clean(text: str) -> str:
    return hide_emails(redact_text(scrub_control(text))).strip()


def _said(text: str | None) -> tuple[str, ...]:
    text = _clean(text or "")
    return (text,) if text else ()


def _joined(facts: Iterable[Outcome], zone: tzinfo) -> list[Outcome]:
    """*facts*, the newest first, with what became of one title on one day told once: a season
    comes in an episode at a time."""
    out: dict[tuple[object, ...], Outcome] = {}
    for fact in sorted(facts, key=lambda f: (f.created_at, f.ref), reverse=True):
        # Each chosen copy has a line of its own.
        copy = fact.why if fact.what.startswith("chosen") else ""
        key = (fact.at.astimezone(zone).date(), fact.what, fact.title, fact.who, copy)
        newest = out.get(key)
        if newest is None:
            out[key] = fact
            continue
        both = dict(newest.seasons)
        for season, episodes in fact.seasons.items():
            both[season] = both.get(season, frozenset()) | episodes
        out[key] = replace(
            newest,
            seasons=both,
            releases=tuple(dict.fromkeys(newest.releases + fact.releases)),
            qualities=tuple(dict.fromkeys(newest.qualities + fact.qualities)),
        )
    return list(out.values())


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
