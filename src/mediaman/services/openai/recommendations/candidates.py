"""The real titles one person's picks are mostly chosen from: TMDB's recommendations for what
they loved, and recent releases in their genres, each with its facts, none of them known to
the person already."""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from itertools import chain, zip_longest
from typing import TYPE_CHECKING, Any

import requests

from mediaman.services.infra import SafeHTTPError
from mediaman.services.openai.recommendations._types import RecommendationItem
from mediaman.services.openai.recommendations.plays import PlayedTitle
from mediaman.services.openai.recommendations.taste import Rating
from mediaman.services.watch_catalog import GENRES, TitleNotFound, TmdbUnavailable
from mediaman.services.watch_catalog import details as tmdb_details
from mediaman.services.watch_catalog import similar as tmdb_similar

if TYPE_CHECKING:
    from mediaman.services.media_meta.tmdb import TmdbClient

logger = logging.getLogger(__name__)

#: Titles whose TMDB recommendations are asked for.
SEEDS_MOST = 8
#: Most candidates sent to the model, which keeps its prompt to a few thousand words.
POOL_MOST = 48
_NEW_MOST = 12
_NEW_GENRES = 3
_NEW_PER_GENRE = 5
_NEW_WITHIN = timedelta(days=270)
_NEW_VOTES_LEAST = 30
_CAST_MOST = 3


@dataclass(frozen=True, slots=True)
class Seed:
    """A title the person loved, which TMDB is asked for others like."""

    media_type: str
    tmdb_id: int
    title: str


@dataclass(frozen=True, slots=True)
class Candidate:
    """A real title, as TMDB tells it. *near* is the seed it was recommended for, None for a
    recent release."""

    media_type: str
    tmdb_id: int
    title: str
    year: int | None
    near: str | None
    genres: tuple[str, ...] = ()
    maker: str | None = None
    cast: tuple[str, ...] = ()
    runtime: int | None = None
    seasons: int | None = None
    rating: float | None = None
    overview: str = ""
    poster_url: str | None = None


def _loved(play: PlayedTitle) -> bool:
    note = play.note
    if note.startswith("left"):
        return False
    return note in ("finished", "watched again") or (
        play.kind == "tv" and note.endswith("episodes")
    )


def seeds_of(
    plays: Sequence[PlayedTitle],
    ratings: Iterable[Rating],
    anchors: Sequence[Sequence[str]] = (),
) -> list[Seed]:
    """Up to SEEDS_MOST titles to ask TMDB about: first one title of each taste lane in turn
    (its *anchors*, as they name played or rated titles), then those rated up, then those
    finished or watched again, newest first. None the person rated down."""
    rated = list(ratings)
    down = {(r.media_type, r.tmdb_id) for r in rated if r.level < 0}
    known: dict[str, Seed] = {}
    for p in plays:
        if p.tmdb_id is not None:
            known.setdefault(p.title.casefold(), Seed(p.kind, p.tmdb_id, p.title))
    for r in rated:
        if r.title and r.level > 0:
            known.setdefault(r.title.casefold(), Seed(r.media_type, r.tmdb_id, r.title))
    by_lane = [[known[a.casefold()] for a in lane if a.casefold() in known] for lane in anchors]
    ordered = chain(
        (seed for turn in zip_longest(*by_lane) for seed in turn if seed is not None),
        (
            Seed(r.media_type, r.tmdb_id, r.title)
            for r in sorted(rated, key=lambda r: -r.level)
            if r.level > 0 and r.title
        ),
        (Seed(p.kind, p.tmdb_id, p.title) for p in plays if p.tmdb_id is not None and _loved(p)),
    )
    seeds: dict[tuple[str, int], Seed] = {}
    for seed in ordered:
        key = (seed.media_type, seed.tmdb_id)
        if key not in down:
            seeds.setdefault(key, seed)
        if len(seeds) == SEEDS_MOST:
            break
    return list(seeds.values())


def _year(item: Mapping[str, Any]) -> int | None:
    released = str(item.get("release_date") or item.get("first_air_date") or "")
    return int(released[:4]) if released[:4].isdigit() else None


def _listed(item: Mapping[str, Any], media_type: str, near: str | None) -> Candidate | None:
    tmdb_id = item.get("id")
    title = item.get("title") or item.get("name")
    if not isinstance(tmdb_id, int) or not isinstance(title, str) or not title.strip():
        return None
    vote = item.get("vote_average")
    return Candidate(
        media_type=media_type,
        tmdb_id=tmdb_id,
        title=title.strip(),
        year=_year(item),
        near=near,
        rating=round(float(vote), 1) if isinstance(vote, int | float) and vote else None,
    )


def candidate_pool(
    client: TmdbClient,
    seeds: Sequence[Seed],
    accept: Callable[[RecommendationItem], bool],
    *,
    today: date,
    has_time: Callable[[], bool],
) -> list[Candidate]:
    """At most POOL_MOST titles TMDB recommends for *seeds*, taken from each seed in turn, and
    of releases of the last nine months in the seeds' commonest genres, each with its facts;
    none that *accept* refuses, nor TMDB marks adult. What TMDB does not answer, or answers
    once *has_time* says no more, is left out. Raises TmdbUnavailable when there were seeds
    and TMDB answered for none of them."""
    near: list[list[Candidate]] = []
    answered = False
    for seed in seeds:
        if not has_time():
            break
        try:
            found = tmdb_similar(client, seed.media_type, seed.tmdb_id)
        except TitleNotFound:
            answered = True
            continue
        except TmdbUnavailable:
            logger.info("recommendations: TMDB gave no titles like a seed", exc_info=True)
            continue
        answered = True
        near.append(
            [c for item in found if (c := _listed(item, seed.media_type, seed.title)) is not None]
        )
    near_kept = _accepted(
        (c for turn in zip_longest(*near) for c in turn if c is not None),
        accept,
        POOL_MOST - _NEW_MOST,
    )
    new = _accepted(_new_releases(client, seeds, today, has_time), accept, _NEW_MOST)
    if seeds and not answered and not new:
        raise TmdbUnavailable("no titles like any seed")
    pool = near_kept + new
    return [full for c in pool if (full := _with_facts(client, c, has_time)) is not None]


def _accepted(
    candidates: Iterable[Candidate], accept: Callable[[RecommendationItem], bool], most: int
) -> list[Candidate]:
    kept: list[Candidate] = []
    for candidate in candidates:
        if len(kept) == most:
            break
        if accept(_as_item(candidate)):
            kept.append(candidate)
    return kept


def _new_releases(
    client: TmdbClient, seeds: Sequence[Seed], today: date, has_time: Callable[[], bool]
) -> list[Candidate]:
    """Recent releases, the most watched first, in the genres the *seeds* most often have."""
    counts: Counter[tuple[str, int]] = Counter()
    for seed in seeds:
        if not has_time():
            return []
        try:
            facts = tmdb_details(client, seed.media_type, seed.tmdb_id, background=True)
        except TmdbUnavailable:
            continue
        for ref in facts.get("genre_refs") or []:
            genre = GENRES.get(str(ref.get("genre")))
            tmdb_genre = genre.tmdb_id(seed.media_type) if genre else None
            if tmdb_genre is not None:
                counts[(seed.media_type, tmdb_genre)] += 1
    since = (today - _NEW_WITHIN).isoformat()
    found: list[Candidate] = []
    for (media_type, genre_id), _ in counts.most_common(_NEW_GENRES):
        if not has_time():
            break
        dated = "primary_release_date" if media_type == "movie" else "first_air_date"
        try:
            payload = client.discover(
                media_type,
                {
                    "with_genres": genre_id,
                    "sort_by": "popularity.desc",
                    "vote_count.gte": _NEW_VOTES_LEAST,
                    f"{dated}.gte": since,
                    f"{dated}.lte": today.isoformat(),
                },
            )
        except (SafeHTTPError, requests.RequestException, ValueError):
            logger.info("recommendations: TMDB gave no recent releases", exc_info=True)
            continue
        listed = [
            c
            for item in payload["results"]
            if isinstance(item, dict) and (c := _listed(item, media_type, None)) is not None
        ]
        found += listed[:_NEW_PER_GENRE]
    return found


def _with_facts(
    client: TmdbClient, candidate: Candidate, has_time: Callable[[], bool]
) -> Candidate | None:
    """*candidate* with its genres, maker, cast and length; as it is when TMDB has not answered,
    and None when its details say it is gone or an adult title."""
    if not has_time():
        return candidate
    try:
        facts = tmdb_details(client, candidate.media_type, candidate.tmdb_id, background=True)
    except TitleNotFound:
        return None
    except TmdbUnavailable:
        return candidate
    rating = facts.get("tmdb_rating")
    return Candidate(
        media_type=candidate.media_type,
        tmdb_id=candidate.tmdb_id,
        title=str(facts.get("title") or candidate.title),
        year=facts.get("year") or candidate.year,
        near=candidate.near,
        genres=tuple(str(g) for g in facts.get("genres") or []),
        maker=facts.get("director") or None,
        cast=tuple(str(c["name"]) for c in (facts.get("cast") or [])[:_CAST_MOST] if c.get("name")),
        runtime=facts.get("runtime_min"),
        seasons=facts.get("season_count"),
        rating=float(rating) if isinstance(rating, int | float) else candidate.rating,
        overview=str(facts.get("overview") or ""),
        poster_url=facts.get("poster_url"),
    )


def _as_item(candidate: Candidate) -> RecommendationItem:
    return {
        "title": candidate.title,
        "year": candidate.year,
        "media_type": candidate.media_type,
        "category": "personal",
        "tmdb_id": candidate.tmdb_id,
        "reason": "",
    }
