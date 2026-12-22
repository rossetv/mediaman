"""The releases a title's quality rules turned down lately, so that an admin can see them.

Only what the rules alone refused is kept: not what a file already there, a failed download
or a full disk kept out. Reading judges each again with the rules as they are now, so a
release the rules would take today is not listed.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Iterable
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

from mediaman.domain.engine import config_store
from mediaman.domain.engine.decide.profiles import base_and_merged, quality_named
from mediaman.domain.engine.decide.types import Candidate, Reason, TitleContext, Verdict
from mediaman.domain.engine.release.profile import QualityProfile
from mediaman.platform.db import write_transaction

logger = logging.getLogger(__name__)

KEPT_FOR = timedelta(days=14)
KEPT_AT_MOST = 500
#: A look can hear of hundreds of releases; this many of them are enough to say why.
AT_MOST_A_LOOK = 10
_MB = 1024 * 1024
#: The rule of a quality no setting allows, which an admin can do nothing about.
_NO_SETTING = "never"

_KEEP = (
    "INSERT INTO turned_down (kind, title_id, season, episode, quality, release_title,"
    " size_bytes, minutes, dolby_vision, languages, at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
    " ON CONFLICT (kind, title_id, season, episode, quality) DO UPDATE SET"
    " release_title = excluded.release_title, size_bytes = excluded.size_bytes,"
    " minutes = excluded.minutes, dolby_vision = excluded.dolby_vision,"
    " languages = excluded.languages, at = excluded.at"
)


def note(
    conn: sqlite3.Connection, verdicts: Iterable[Verdict], ctx: TitleContext, now: datetime
) -> None:
    """Keep what the rules refused of one look at a title. A failure is logged, never
    raised: the look goes on without it."""
    try:
        rows = _rows(verdicts, ctx, now)
        if not rows:
            return
        with write_transaction(conn):
            conn.executemany(_KEEP, rows)
            conn.execute("DELETE FROM turned_down WHERE at < ?", ((now - KEPT_FOR).isoformat(),))
            conn.execute(
                "DELETE FROM turned_down WHERE rowid IN"
                " (SELECT rowid FROM turned_down ORDER BY at DESC, rowid DESC LIMIT -1 OFFSET ?)",
                (KEPT_AT_MOST,),
            )
    except Exception as exc:
        # The type alone: an error's words may hold a download link with its key.
        logger.warning(
            "turned-down releases of %s %s were not kept: %s",
            ctx.unit.kind,
            ctx.unit.title_id,
            type(exc).__name__,
        )


def _rows(verdicts: Iterable[Verdict], ctx: TitleContext, now: datetime) -> list[tuple[Any, ...]]:
    rows: dict[tuple[int, int, str], tuple[Any, ...]] = {}
    for verdict in verdicts:
        if not verdict.rejections or any(
            r.reason is not Reason.PROFILE for r in verdict.rejections
        ):
            continue
        candidate = verdict.candidate
        series = candidate.parsed.series
        minutes = None
        if ctx.runtime_minutes and not (series is not None and series.is_special):
            minutes = ctx.runtime_minutes * max(1, len(candidate.episode_ids))
        languages = list(candidate.languages)
        refused = ctx.merged.refusal(
            candidate.parsed.name,
            candidate.quality,
            languages=languages,
            dolby_vision=candidate.dolby_vision,
            original_language=ctx.original_language,
            size_mb=candidate.size_bytes / _MB if candidate.size_bytes else None,
            runtime_minutes=minutes,
        )
        if refused is None or refused[0] == _NO_SETTING:
            continue
        season, episode = _place(candidate, ctx)
        rows.setdefault(
            (season, episode, candidate.quality.name),
            (
                ctx.unit.kind,
                ctx.unit.title_id,
                season,
                episode,
                candidate.quality.name,
                candidate.name,
                candidate.size_bytes or None,
                minutes,
                int(candidate.dolby_vision),
                json.dumps(languages),
                now.isoformat(),
            ),
        )
        if len(rows) == AT_MOST_A_LOOK:
            break
    return list(rows.values())


def _place(candidate: Candidate, ctx: TitleContext) -> tuple[int, int]:
    """The season and episode a release is listed under: -1 for a film's both, and for the
    episode of a whole season."""
    if ctx.unit.kind == "movie":
        return -1, -1
    first = next(e for e in ctx.episodes if e.id == candidate.episode_ids[0])
    return first.season, -1 if candidate.season_pack else first.number


def recent(conn: sqlite3.Connection, now: datetime) -> list[dict[str, Any]]:
    """What is still turned down by the rules of now, newest first."""
    rows = conn.execute(
        "SELECT * FROM turned_down WHERE at >= ? ORDER BY at DESC, rowid DESC",
        ((now - KEPT_FOR).isoformat(),),
    ).fetchall()
    titles: dict[tuple[str, int], tuple[sqlite3.Row, QualityProfile] | None] = {}
    items = []
    for row in rows:
        key = row["kind"], row["title_id"]
        if key not in titles:
            titles[key] = _title(conn, *key)
        found = titles[key]
        if found is None:
            continue
        title, profile = found
        release: dict[str, Any] = {
            "name": row["release_title"],
            "quality": quality_named(row["quality"]),
            "languages": json.loads(row["languages"]),
            "dolby_vision": bool(row["dolby_vision"]),
            "original_language": title["original_language"],
            "size_mb": row["size_bytes"] / _MB if row["size_bytes"] else None,
            "runtime_minutes": row["minutes"],
        }
        refused = profile.refusal(**release)
        if refused is None or refused[0] == _NO_SETTING:
            continue
        own = title["profile_id"]
        items.append(
            {
                "at": row["at"],
                "kind": row["kind"],
                "title": title["title"],
                "year": title["year"],
                "season": None if row["season"] < 0 else row["season"],
                "episode": None if row["episode"] < 0 else row["episode"],
                "quality": row["quality"],
                "size_bytes": row["size_bytes"],
                "release": row["release_title"],
                "library": None if own is not None else title["plex_library_id"],
                "profile_id": own,
                "rule": refused[0],
                "word": _word(profile, release) if refused[0] == "terms" else None,
            }
        )
    return items


def _title(
    conn: sqlite3.Connection, kind: str, title_id: int
) -> tuple[sqlite3.Row, QualityProfile] | None:
    """A title and the rules it is judged by now; None when it is gone or has none."""
    table = "engine_movies" if kind == "movie" else "engine_series"
    # rationale: the table name is one of the two literals above.
    title = conn.execute(f"SELECT * FROM {table} WHERE id = ?", (title_id,)).fetchone()
    if title is None:
        return None
    library = None
    if title["plex_library_id"] is not None:
        library = config_store.get_library_settings(conn, title["plex_library_id"])

    def profile(profile_id: int | None) -> dict[str, Any] | None:
        return None if profile_id is None else config_store.get_profile(conn, profile_id)

    try:
        profiles = base_and_merged(
            profile(library["profile_id"] if library else None),
            profile(title["profile_id"]),
            title["profile_overrides"],
        )
    except ValueError as exc:
        logger.warning("the rules of %s %s cannot be read: %s", kind, title_id, exc)
        return None
    return None if profiles is None else (title, profiles[1])


def _word(profile: QualityProfile, release: dict[str, Any]) -> str | None:
    """The first of the refused words that alone would refuse the release."""
    for term in profile.refused_terms:
        refused = replace(profile, refused_terms=(term,)).refusal(**release)
        if refused is not None and refused[0] == "terms":
            return term
    return None
