"""Shadow mode: what the engine would have grabbed, kept.

While the gate is ``shadow`` the engine decides but grabs nothing; each pick is stored in
``engine_shadow_decisions`` (the same pick decided again updates its row, and rows not decided
for ``KEEP_DAYS`` are pruned).
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta

from mediaman.domain.engine.decide.types import Candidate, TitleContext
from mediaman.platform.db.connection import write_transaction

KEEP_DAYS = 30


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
