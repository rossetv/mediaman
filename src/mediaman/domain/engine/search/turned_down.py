"""The releases a title's quality rules turned down lately, so that an admin can see them.

Only what the rules alone refused is kept: not what a file already there, a failed download
or a full disk kept out. Reading judges each again with the rules as they are now, so a
release the rules would take today is not listed.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

from mediaman.domain.engine import config_store
from mediaman.domain.engine.decide import planner
from mediaman.domain.engine.decide.profiles import base_and_merged, quality_named
from mediaman.domain.engine.decide.types import Candidate, Reason, TitleContext, Verdict
from mediaman.domain.engine.library.namesakes import FILMS_NOT_THERE_SQL, NOT_THERE_SQL
from mediaman.domain.engine.live import reads
from mediaman.domain.engine.release import quality as q
from mediaman.domain.engine.release.profile import QualityProfile
from mediaman.platform.db import write_transaction
from mediaman.shared.time import parse_iso_utc

logger = logging.getLogger(__name__)

KEPT_FOR = timedelta(days=14)
#: A look can hear of hundreds of releases; this many of them are enough to say why.
AT_MOST_A_LOOK = 10
_MB = 1024 * 1024
#: The rule of a quality no setting allows, which an admin can do nothing about.
_NO_SETTING = "never"
#: Cinema recordings and screeners: a setting can let them in, but nobody is asked to.
_CINEMA = frozenset(
    x.name for x in (q.WORKPRINT, q.CAM, q.TELESYNC, q.TELECINE, q.REGIONAL, q.DVDSCR)
)
#: What switches each rule off; ``lo`` and ``hi`` move an end of the allowed qualities.
_LIFTED: dict[str, dict[str, Any]] = {
    "dv": {"dolby_vision_allowed": True},
    "terms": {"refused_terms": ()},
    "language": {"refuse_without_preferred_language": False},
    "small": {"min_mb_per_minute": None},
    "big": {"max_mb_per_minute": None},
}
#: The stored setting behind each rule, but for the refused words, which only add up.
FIELD = {
    "lo": "min_quality",
    "hi": "max_quality",
    "dv": "dolby_vision_allowed",
    "language": "refuse_without_preferred",
    "small": "min_mb_per_min",
    "big": "max_mb_per_min",
}
_MOVIE_PLACE = (-1, -1)
#: The season and episode of each thing of a title, and whether it is missing or here.
_Places = dict[tuple[int, int], tuple[bool, bool]]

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
        if not (series is not None and series.is_special):
            # The length the search judged its size by: a double-length episode's own.
            places = [(e.season, e.number) for e in ctx.episodes if e.id in candidate.episode_ids]
            minutes = ctx.show.runs(places) if ctx.show else None
            if minutes is None and ctx.runtime_minutes:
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
    items = []
    for row, title, profile, release, rule in _still_refused(conn, now):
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
                "rule": rule,
                "word": _words(profile, release)[0] if rule == "terms" else None,
            }
        )
    return items


def count(conn: sqlite3.Connection, now: datetime) -> int:
    """How many ``recent`` lists, without working out what it says of each."""
    return sum(1 for _ in _still_refused(conn, now))


def _still_refused(
    conn: sqlite3.Connection, now: datetime
) -> Iterator[tuple[sqlite3.Row, sqlite3.Row, QualityProfile, dict[str, Any], str]]:
    """Each kept release the rules of now still refuse: its row, title, rules, itself as
    ``refusal`` takes it and the rule that refuses it."""
    for row, title, profile, release, refused in _judged(conn, now):
        if refused is not None and refused[0] != _NO_SETTING:
            yield row, title, profile, release, refused[0]


def _judged(
    conn: sqlite3.Connection, now: datetime
) -> Iterator[
    tuple[sqlite3.Row, sqlite3.Row, QualityProfile, dict[str, Any], tuple[str, str] | None]
]:
    """Each kept release with what the rules of now say of it, None where they take it."""
    rows = conn.execute(
        "SELECT * FROM turned_down WHERE at >= ? ORDER BY at DESC, rowid DESC",
        ((now - KEPT_FOR).isoformat(),),
    ).fetchall()
    titles = _titles(conn) if rows else {}
    for row in rows:
        found = titles.get((row["kind"], row["title_id"]))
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
        yield row, title, profile, release, profile.refusal(**release)


def _titles(conn: sqlite3.Connection) -> dict[tuple[str, int], tuple[sqlite3.Row, QualityProfile]]:
    """Each title with something kept and the rules it is judged by now, read all at once;
    one with no rules, or rules that cannot be read, is left out."""
    libraries = {s["plex_library_id"]: s for s in config_store.list_library_settings(conn)}
    profiles = {p["id"]: p for p in config_store.list_profiles(conn)}
    found = {}
    for kind, table in (("tv", "engine_series"), ("movie", "engine_movies")):
        # rationale: the table name is one of the two literals above.
        for title in conn.execute(
            f"SELECT * FROM {table} WHERE id IN"  # nosec B608
            " (SELECT title_id FROM turned_down WHERE kind = ?)",
            (kind,),
        ):
            library = libraries.get(title["plex_library_id"])
            try:
                judged = base_and_merged(
                    profiles.get(library["profile_id"]) if library else None,
                    profiles.get(title["profile_id"]),
                    title["profile_overrides"],
                )
            except ValueError as exc:
                logger.warning("the rules of %s %s cannot be read: %s", kind, title["id"], exc)
                continue
            if judged is not None:
                found[kind, title["id"]] = (title, judged[1])
    return found


def _words(profile: QualityProfile, release: dict[str, Any]) -> list[str]:
    """Each of the refused words that alone would refuse the release."""
    found = []
    for term in profile.refused_terms:
        refused = replace(profile, refused_terms=(term,)).refusal(**release)
        if refused is not None and refused[0] == "terms":
            found.append(term)
    return found


def _set_by_title(title: sqlite3.Row, rule: str, words: list[str]) -> bool:
    """Whether the title's overrides, not its library, set what keeps the release out."""
    overrides = json.loads(title["profile_overrides"] or "{}")
    if rule == "terms":
        return not set(words).isdisjoint(overrides.get("refused_terms", ()))
    return FIELD[rule] in overrides


def _covered(places: _Places, row: sqlite3.Row) -> list[tuple[bool, bool]]:
    """Whether each thing a kept release would bring is missing and whether it is here."""
    season, episode = row["season"], row["episode"]
    if row["kind"] == "tv" and episode < 0:
        return [state for place, state in places.items() if place[0] == season]
    return [places.get((season, episode), (False, False))]


def _leave_out(
    states: dict[tuple[str, int], _Places], taken: Iterable[sqlite3.Row]
) -> set[tuple[str, int]]:
    """No setting keeps out what has a kept copy the rules take: it is not missing for this.
    The titles with such a thing."""
    found = set()
    for row in taken:
        key = (row["kind"], row["title_id"])
        places = states.get(key, {})
        season, episode = row["season"], row["episode"]
        for place, (lacking, there) in list(places.items()):
            whole = row["kind"] == "tv" and episode < 0 and place[0] == season
            if lacking and (whole or place == (season, episode)):
                places[place] = (False, there)
                found.add(key)
    return found


def keeping(conn: sqlite3.Connection, now: datetime, kind: str, title_id: int) -> list[str]:
    """Every rule that refuses the newest kept copy of something of the title still missing."""
    states = _places(conn, now)
    judged = [j for j in _judged(conn, now) if (j[0]["kind"], j[0]["title_id"]) == (kind, title_id)]
    _leave_out(states, (row for row, *_, refused in judged if refused is None))
    places = states.get((kind, title_id), {})
    for row, _, profile, release, refused in judged:
        if refused is None or not any(lacking for lacking, _ in _covered(places, row)):
            continue
        rules: list[str] = []
        while refused is not None and refused[0] != _NO_SETTING:
            rules.append(refused[0])
            # A quality on no ladder cannot be let in, so nothing past it can be told.
            if profile.rank(release["quality"]) is None:
                break
            profile = _lifted(profile, refused[0], release["quality"])
            refused = profile.refusal(**release)
        return rules
    return []


def kept_out(conn: sqlite3.Connection, now: datetime) -> dict[str, Any]:
    """Each title still missing with a copy that one setting alone keeps out, told by the best
    such copy; and how many titles have only copies nothing can read, or have come since."""
    refused: dict[tuple[str, int], list[tuple[Any, ...]]] = defaultdict(list)
    taken = []
    for row, title, profile, release, said in _judged(conn, now):
        if said is None:
            taken.append(row)
        elif said[0] != _NO_SETTING:
            refused[row["kind"], row["title_id"]].append((row, title, profile, release, said[0]))
    states = _places(conn, now) if refused else {}
    offered = _leave_out(states, taken)
    items = []
    unreadable = arrived = 0
    for key, copies in refused.items():
        places = states.get(key, {})
        missing, here = [], False
        for copy in copies:
            covered = _covered(places, copy[0])
            if any(lacking for lacking, _ in covered):
                missing.append(copy)
            here = here or any(there for _, there in covered)
        if not missing:
            arrived += here and key not in offered
            continue
        unreadable += all(c[3]["quality"] == q.UNKNOWN for c in missing)
        alone = [c for c in missing if _alone(c[2], c[3], c[4])]
        if not alone:
            continue
        keeps = Counter(c[4] for c in alone)
        best = max(alone, key=lambda c: (c[2].rank(c[3]["quality"]), keeps[c[4]]))
        if best[4] == "hi":
            # The smallest step up that lets a copy in; a step down is the highest one already.
            higher = [c for c in alone if c[4] == "hi"]
            best = min(higher, key=lambda c: c[2].rank(c[3]["quality"]))
        row, title, profile, release, rule = best
        words = _words(profile, release) if rule == "terms" else []
        own = title["profile_id"]
        theirs = own is not None or _set_by_title(title, rule, words)
        items.append(
            {
                "ref": f"tmdb-{key[0]}-{title['tmdb_id']}",
                "title": title["title"],
                "year": title["year"],
                "kind": key[0],
                "what": _what(places) if key[0] == "tv" else "",
                "rule": rule,
                "quality": row["quality"],
                "words": words,
                "library": None if theirs else title["plex_library_id"],
                "profile_id": own,
            }
        )
    items.sort(key=lambda i: (i["title"].casefold(), i["ref"]))
    return {"items": items, "unreadable": unreadable, "arrived": arrived}


def _alone(profile: QualityProfile, release: dict[str, Any], rule: str) -> bool:
    """Whether changing the one setting *rule* names would let the release in."""
    quality = release["quality"]
    if quality == q.UNKNOWN or quality.name in _CINEMA or profile.rank(quality) is None:
        return False
    return _lifted(profile, rule, quality).refusal(**release) is None


def _lifted(profile: QualityProfile, rule: str, quality: q.Quality) -> QualityProfile:
    """*profile* with the one rule switched off that keeps *quality* out."""
    change = _LIFTED.get(rule) or {"max_quality" if rule == "hi" else "min_quality": quality}
    return replace(profile, **change)


def _places(conn: sqlite3.Connection, now: datetime) -> dict[tuple[str, int], _Places]:
    """Of each title with something kept: what is missing (wanted, out, with no right file and
    none on its way) and what is here. A show's places are its episodes that have aired."""
    found: dict[tuple[str, int], _Places] = defaultdict(dict)
    # rationale: the text put into these statements is the module's own constants.
    for r in conn.execute(
        "SELECT m.id, m.release_date, m.monitored AND m.evicted_at IS NULL AS wanted,"  # nosec B608
        f" m.file_id IS NOT NULL AND m.file_id NOT IN ({FILMS_NOT_THERE_SQL}) AS there,"
        " EXISTS (SELECT 1 FROM engine_grab_items i WHERE i.active = 1 AND i.movie_id = m.id)"
        " AS coming FROM engine_movies m"
        " WHERE m.id IN (SELECT title_id FROM turned_down WHERE kind = 'movie')"
    ):
        out = parse_iso_utc(r["release_date"])
        lacking = r["wanted"] and not (r["there"] or r["coming"]) and (out is None or out <= now)
        found["movie", r["id"]][_MOVIE_PLACE] = (bool(lacking), bool(r["there"]))
    for r in conn.execute(
        "SELECT e.series_id, e.season_number, e.episode_number, e.air_date_utc,"  # nosec B608
        " s.monitored AND n.monitored AND n.evicted_at IS NULL AND e.monitored AS wanted,"
        f" e.file_id IS NOT NULL AND e.file_id NOT IN ({NOT_THERE_SQL}) AS there,"
        " EXISTS (SELECT 1 FROM engine_grab_items i WHERE i.active = 1 AND i.episode_id = e.id)"
        " AS coming FROM engine_episodes e"
        " JOIN engine_series s ON s.id = e.series_id"
        " JOIN engine_seasons n ON n.series_id = e.series_id AND n.season_number = e.season_number"
        " WHERE e.series_id IN (SELECT title_id FROM turned_down WHERE kind = 'tv')"
        f" AND {reads.COUNTED}",
        (reads.sql_time(now),),
    ):
        aired = planner.aired_at(r["air_date_utc"])
        if aired is None or aired > now:
            continue
        places = found["tv", r["series_id"]]
        place = (r["season_number"], r["episode_number"])
        lacking = bool(r["wanted"] and not (r["there"] or r["coming"]))
        was_lacking, was_there = places.get(place, (False, False))
        places[place] = (lacking or was_lacking, bool(r["there"]) or was_there)
    return found


def _what(places: _Places) -> str:
    """Which part of a show is missing, in the app's words; "" for the whole of it."""
    missing = {place for place, (lacking, _) in places.items() if lacking}
    regular = {place for place in places if place[0]}
    if regular and regular <= missing:
        return ""
    seasons = sorted({season for season, _ in missing})
    whole = all(place in missing for place in places if place[0] in seasons)
    if whole and len(seasons) > 1:
        return f"{len(seasons)} seasons"
    if whole:
        return f"Season {seasons[0]}" if seasons[0] else "Specials"
    if len(missing) > 1:
        return f"{len(missing)} episodes"
    [(season, number)] = missing
    return f"Season {season}, episode {number}" if season else f"Special {number}"
