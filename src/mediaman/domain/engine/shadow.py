"""Shadow mode: what the engine would have grabbed, kept and set beside what the arrs grabbed.

While the gate is ``shadow`` the engine decides but grabs nothing; each pick is stored in
``engine_shadow_decisions`` (the same pick decided again updates its row, and rows not decided
for ``KEEP_DAYS`` are pruned). ``compare`` puts those picks beside the arrs' grab history, one
row per movie or per season of a show:

- ``agree``: on every episode both sides took (or for a movie, on the film) they took the same
  release, or one of the same quality from the same release group;
- ``differ``: both grabbed, but not the same: a release that disagrees, or other episodes;
- ``engine_only`` and ``arr_only``: only one side grabbed anything there.

The arrs are only read (their history over GET), never written.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, Protocol

from mediaman.domain.engine.decide.types import Candidate, TitleContext
from mediaman.domain.engine.release import quality as q
from mediaman.domain.engine.release.parsed import parse_release
from mediaman.platform.db.connection import write_transaction

logger = logging.getLogger(__name__)

KEEP_DAYS = 30
#: How far back the arrs' history is read: at most this many pages of _PAGE_SIZE grabs.
MAX_PAGES = 8
_PAGE_SIZE = 250
#: How long before the engine's first decision an arr grab still counts as the same take.
_GRAB_BEFORE_DECISION = timedelta(hours=1)

Verdict = Literal["differ", "engine_only", "arr_only", "agree"]
VERDICTS: tuple[Verdict, ...] = ("differ", "engine_only", "arr_only", "agree")
_NOT_ALNUM = re.compile(r"[^a-z0-9]+")


# === Writing the engine's picks ===


def record(
    conn: sqlite3.Connection,
    picks: Iterable[Candidate],
    ranked: Sequence[Candidate],
    ctx: TitleContext,
    *,
    origin: str,
    now: datetime,
) -> None:
    """Store each of *picks* (taken from *ranked*, best first) as decided at *now*, and prune
    decisions older than ``KEEP_DAYS``."""
    numbers = {e.id: (e.season, e.number) for e in ctx.episodes}
    stamp = now.isoformat()
    unit = ctx.unit
    with write_transaction(conn):
        for pick in picks:
            row = conn.execute(
                "SELECT name FROM engine_indexers WHERE id = ?", (pick.indexer_id,)
            ).fetchone()
            episodes = sorted(numbers[i] for i in pick.episode_ids if i in numbers)
            conn.execute(
                "INSERT INTO engine_shadow_decisions (kind, title_id, title, year, tmdb_id,"
                " tvdb_id, season_number, episodes, release_title, guid, indexer_id, indexer,"
                " quality, release_group, size_bytes, reason, origin, first_decided_at,"
                " decided_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT (kind, title_id, indexer_id, guid) DO UPDATE SET"
                " release_title = excluded.release_title, episodes = excluded.episodes,"
                " season_number = excluded.season_number, quality = excluded.quality,"
                " release_group = excluded.release_group, size_bytes = excluded.size_bytes,"
                " reason = excluded.reason, origin = excluded.origin,"
                " decided_at = excluded.decided_at",
                (
                    unit.kind,
                    unit.title_id,
                    ctx.names[0] if ctx.names else "",
                    ctx.year,
                    ctx.tmdb_id,
                    ctx.tvdb_id,
                    unit.season,
                    json.dumps([list(e) for e in episodes]),
                    pick.name,
                    pick.guid,
                    pick.indexer_id,
                    row[0] if row else None,
                    pick.quality.name,
                    pick.parsed.release_group,
                    pick.size_bytes,
                    why_first(pick, ranked, ctx),
                    origin,
                    stamp,
                    stamp,
                ),
            )
        conn.execute(
            "DELETE FROM engine_shadow_decisions WHERE decided_at < ?",
            ((now - timedelta(days=KEEP_DAYS)).isoformat(),),
        )


def why_first(pick: Candidate, ranked: Sequence[Candidate], ctx: TitleContext) -> str:
    """Why *pick* won over the next best release that holds any of the same episodes."""
    held = set(pick.episode_ids)
    rival = next(
        (
            c
            for c in ranked
            if not _same_post(c, pick) and (ctx.unit.kind == "movie" or held & set(c.episode_ids))
        ),
        None,
    )
    if rival is None:
        return "the only release accepted"
    of = f"of {len(ranked)} accepted"
    mine, theirs = ctx.merged.rank(pick.quality), ctx.merged.rank(rival.quality)
    if mine != theirs:
        return f"better quality than the next best ({rival.quality.name}), {of}"
    if pick.revision != rival.revision:
        return f"a proper or repack the next best is not, {of}"
    score = ctx.merged.ranking_score
    if score(list(pick.languages), pick.dolby_vision, ctx.original_language) != score(
        list(rival.languages), rival.dolby_vision, ctx.original_language
    ):
        return f"better languages than the next best, {of}"
    if pick.season_pack and not rival.season_pack:
        return f"a season pack, {of}"
    if pick.indexer_priority != rival.indexer_priority:
        return f"from a higher-priority indexer than the next best, {of}"
    return f"the same quality as the next best, but newer or larger, {of}"


def _same_post(ranked: Candidate, pick: Candidate) -> bool:
    """Whether *pick* is *ranked* or one of its copies on another indexer."""
    return any(
        (c.indexer_id, c.guid) == (pick.indexer_id, pick.guid) for c in (ranked, *ranked.fallbacks)
    )


# === Reading both sides ===


@dataclass(frozen=True)
class Pick:
    """One release one side took. ``episodes`` holds (season, episode) pairs, empty for a
    movie; ``reason`` is set on the engine's side only."""

    kind: Literal["movie", "tv"]
    #: The tmdb id of a movie, the tvdb id of a show; None when not known.
    outside_id: int | None
    title: str
    year: int | None
    season: int | None
    episodes: frozenset[tuple[int, int]]
    release_title: str
    quality: str
    release_group: str | None
    indexer: str | None
    size_bytes: int | None
    at: str
    reason: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "release_title": self.release_title,
            "quality": self.quality,
            "release_group": self.release_group,
            "indexer": self.indexer,
            "size_bytes": self.size_bytes,
            "episodes": [list(e) for e in sorted(self.episodes)],
            "at": self.at,
            "reason": self.reason,
        }


def engine_picks(conn: sqlite3.Connection, since: datetime) -> list[Pick]:
    """The engine's shadow picks decided at or after *since*, each dated by its first decision."""
    rows = conn.execute(
        "SELECT * FROM engine_shadow_decisions WHERE decided_at >= ? ORDER BY first_decided_at",
        (since.isoformat(),),
    ).fetchall()
    return [
        Pick(
            kind=r["kind"],
            outside_id=r["tmdb_id"] if r["kind"] == "movie" else r["tvdb_id"],
            title=r["title"],
            year=r["year"],
            season=r["season_number"],
            episodes=frozenset((int(s), int(e)) for s, e in json.loads(r["episodes"])),
            release_title=r["release_title"],
            quality=r["quality"],
            release_group=r["release_group"],
            indexer=r["indexer"],
            size_bytes=r["size_bytes"],
            at=r["first_decided_at"],
            reason=r["reason"],
        )
        for r in rows
    ]


class HistoryReader(Protocol):
    """An arr client: one page of a paged GET endpoint as ``(records, totalRecords)``."""

    def _get_page(self, path: str, *, quick: bool = False) -> tuple[list[dict[str, Any]], int]: ...


def arr_picks(
    client: HistoryReader, kind: Literal["movie", "tv"], since: datetime
) -> tuple[list[Pick], datetime]:
    """What Radarr (*kind* ``movie``) or Sonarr (``tv``) grabbed at or after *since*, and the
    time from which that is complete: *since*, or later when the window held more grabs than
    ``MAX_PAGES`` pages.

    Sonarr writes one history row per episode of a grab; those are joined into one pick.
    Quality and group are read from the release name by the engine's own parser, so both
    sides are named alike. Raises what the client raises when the arr cannot be read.
    """
    include = "includeMovie=true" if kind == "movie" else "includeSeries=true&includeEpisode=true"
    records: list[dict[str, Any]] = []
    complete_since = since
    for page in range(1, MAX_PAGES + 1):
        found, total = client._get_page(
            f"/api/v3/history?eventType=1&page={page}&pageSize={_PAGE_SIZE}"
            f"&sortKey=date&sortDirection=descending&{include}"
        )
        fresh = [r for r in found if (when := _when(r)) is not None and when >= since]
        records.extend(fresh)
        if len(fresh) < len(found) or not found or page * _PAGE_SIZE >= total:
            break
    else:
        complete_since = min((w for r in records if (w := _when(r)) is not None), default=since)
    grabs: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in records:
        if str(r.get("eventType", "grabbed")).lower() != "grabbed":
            continue
        grabs[str(r.get("downloadId") or r.get("id") or r.get("sourceTitle"))].append(r)
    picks = [p for rows in grabs.values() if (p := _arr_pick(rows, kind)) is not None]
    return picks, complete_since


def _when(record: Mapping[str, Any]) -> datetime | None:
    try:
        when = datetime.fromisoformat(str(record.get("date") or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    # An arr date with no zone is UTC; left bare it cannot be compared with an aware one.
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def _arr_pick(rows: list[dict[str, Any]], kind: Literal["movie", "tv"]) -> Pick | None:
    first = rows[0]
    owner = first.get("movie" if kind == "movie" else "series")
    owner = owner if isinstance(owner, Mapping) else {}
    outside_id = owner.get("tmdbId" if kind == "movie" else "tvdbId")
    episodes: set[tuple[int, int]] = set()
    for r in rows:
        ep = r.get("episode")
        if isinstance(ep, Mapping):
            season, number = ep.get("seasonNumber"), ep.get("episodeNumber")
            if isinstance(season, int) and isinstance(number, int):
                episodes.add((season, number))
    if kind == "tv" and not episodes:
        return None
    data = first.get("data")
    data = data if isinstance(data, Mapping) else {}
    release_title = str(first.get("sourceTitle") or "")
    parsed = parse_release(release_title, kind)
    quality = parsed.quality.name
    if quality == q.UNKNOWN.name:
        reported = first.get("quality")
        inner = reported.get("quality") if isinstance(reported, Mapping) else None
        quality = str(inner.get("name") or quality) if isinstance(inner, Mapping) else quality
    size = str(data.get("size") or "")
    return Pick(
        kind=kind,
        outside_id=outside_id if isinstance(outside_id, int) and outside_id > 0 else None,
        title=str(owner.get("title") or first.get("sourceTitle") or ""),
        year=owner.get("year") if isinstance(owner.get("year"), int) else None,
        season=min(s for s, _ in episodes) if episodes else None,
        episodes=frozenset(episodes),
        release_title=release_title,
        quality=quality,
        release_group=parsed.release_group or str(data.get("releaseGroup") or "") or None,
        indexer=str(data.get("indexer") or "") or None,
        size_bytes=int(size) if size.isdigit() else None,
        at=str(first.get("date") or ""),
    )


# === Comparing ===


@dataclass(frozen=True)
class Row:
    verdict: Verdict
    kind: Literal["movie", "tv"]
    title: str
    year: int | None
    season: int | None
    engine: tuple[Pick, ...]
    arr: tuple[Pick, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "verdict": self.verdict,
            "kind": self.kind,
            "title": self.title,
            "year": self.year,
            "season": self.season,
            "engine": [p.as_dict() for p in self.engine],
            "arr": [p.as_dict() for p in self.arr],
        }


def compare(
    engine: Iterable[Pick], arr: Iterable[Pick], since: datetime | None = None
) -> list[Row]:
    """One row per movie and per season of a show that either side took, disagreements first,
    then by title and season.

    An arr grab before *since* is set beside the engine's picks only when the engine first
    decided the same unit no later than shortly after that grab; otherwise it is left out."""
    sides: dict[tuple[object, ...], tuple[list[Pick], list[Pick]]] = defaultdict(lambda: ([], []))
    engine, arr = list(engine), list(arr)
    # A title one side knows no outside id for is matched by name to one the other side does.
    ids: dict[tuple[str, str], int] = {
        (p.kind, _name(p.title)): p.outside_id for p in (*engine, *arr) if p.outside_id is not None
    }
    for pick in engine:
        sides[_unit(pick, ids)][0].append(pick)
    first_decided: dict[tuple[object, ...], datetime] = {}
    for pick in engine:
        unit, when = _unit(pick, ids), _when({"date": pick.at})
        if when is not None and when < first_decided.get(unit, when + timedelta(1)):
            first_decided[unit] = when
    for pick in arr:
        unit = _unit(pick, ids)
        if since is not None and (when := _when({"date": pick.at})) is not None and when < since:
            first = first_decided.get(unit)
            if first is None or when < first - _GRAB_BEFORE_DECISION:
                continue
        sides[unit][1].append(pick)
    rows = []
    for mine, theirs in sides.values():
        named = (mine or theirs)[0]
        rows.append(
            Row(
                verdict=_verdict(mine, theirs),
                kind=named.kind,
                title=named.title,
                year=named.year,
                season=_season(named),
                engine=tuple(mine),
                arr=tuple(theirs),
            )
        )
    order = {v: i for i, v in enumerate(VERDICTS)}
    return sorted(rows, key=lambda r: (order[r.verdict], r.title.lower(), r.season or 0))


def counts(rows: Iterable[Row]) -> dict[str, int]:
    seen = Counter(r.verdict for r in rows)
    return {v: seen[v] for v in VERDICTS}


def _season(pick: Pick) -> int | None:
    if pick.episodes:
        return min(s for s, _ in pick.episodes)
    return pick.season


def _unit(pick: Pick, ids: Mapping[tuple[str, str], int]) -> tuple[object, ...]:
    who: object = pick.outside_id
    if who is None:
        who = ids.get((pick.kind, _name(pick.title)), _name(pick.title))
    return (pick.kind, who, _season(pick) if pick.kind == "tv" else None)


def _verdict(mine: list[Pick], theirs: list[Pick]) -> Verdict:
    if not theirs:
        return "engine_only"
    if not mine:
        return "arr_only"
    if mine[0].kind == "movie":
        return "agree" if any(_same(a, b) for a in mine for b in theirs) else "differ"
    shared = set().union(*(p.episodes for p in mine)) & set().union(*(p.episodes for p in theirs))
    if not shared:
        return "differ"
    for episode in shared:
        ours = [p for p in mine if episode in p.episodes]
        others = [p for p in theirs if episode in p.episodes]
        if not any(_same(a, b) for a in ours for b in others):
            return "differ"
    return "agree"


def _same(a: Pick, b: Pick) -> bool:
    if _name(a.release_title) == _name(b.release_title):
        return True
    return (
        a.quality.lower() == b.quality.lower()
        and bool(a.release_group)
        and (a.release_group or "").lower() == (b.release_group or "").lower()
    )


def _name(text: str) -> str:
    return _NOT_ALNUM.sub("", text.lower())
