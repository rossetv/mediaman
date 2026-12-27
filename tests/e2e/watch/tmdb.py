"""TMDB as the made-up library would have it: each film and show, evicted ones too, with an
overview, a poster, a cast and a director, and a show's seasons and their episodes. Search finds
a title whose name holds the words typed; trending, popular and discovery list the made-up
titles; a title it does not know is a 404, as TMDB answers."""

from __future__ import annotations

import json
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from functools import cache

from tests.e2e.watch import library as lib
from tests.e2e.watch import states

_PEOPLE = (
    "Mara Ellison",
    "Tobias Grey",
    "Ines Whitlock",
    "Dev Anand Rao",
    "Clara Holm",
    "Jonah Pike",
    "Odile Marchand",
    "Sam Okafor",
    "Hattie Brook",
    "Luca Ferrante",
    "Nia Calloway",
    "Arlo Penrose",
)
_GENRES = ((18, "Drama"), (35, "Comedy"), (53, "Thriller"), (9648, "Mystery"), (10749, "Romance"))
_TV_GENRES = (18, 35, 9648)
_EPISODES = lib.EPISODES


@dataclass(frozen=True)
class _Title:
    tmdb_id: int
    title: str
    year: int
    #: a show's season numbers; None for a film
    seasons: tuple[int, ...] | None = None
    tvdb_id: int | None = None
    #: a show of the library's or of TMDB's alone, as a state has it
    spec: lib.Show | None = None


@cache
def _titles() -> dict[tuple[str, int], _Title]:
    """Every film and show by ("movie" or "tv", TMDB id)."""
    out: dict[tuple[str, int], _Title] = {}
    for i, m in enumerate(lib.MOVIES):
        out["movie", 5000 + i] = _Title(5000 + i, m.title, m.year)
    for k, m in enumerate(lib.OUTSIDE_MOVIES):
        out["movie", 5500 + k] = _Title(5500 + k, m.title, m.year)
    specs = {s.title: s for s in (*lib.SHOWS, *lib.OUTSIDE_SHOWS)}
    seasons: dict[str, set[int]] = {t: {*s.seasons, *s.unheld} for t, s in specs.items()}
    years = {t: s.year for t, s in specs.items()}
    for e in lib.EVICTIONS:
        tmdb, tvdb = states.evicted_ids(e)
        if e.show is None and tmdb is not None:
            out.setdefault(("movie", tmdb), _Title(tmdb, e.title, 2019))
        elif e.show is not None and e.season is not None:
            seasons.setdefault(e.show, set()).add(e.season)
    for show, numbers in seasons.items():
        tvdb = states.title_ids(f"{show} · Season {min(numbers)}")[1]
        assert tvdb is not None
        tmdb = states.show_tmdb(tvdb)
        out["tv", tmdb] = _Title(
            tmdb, show, years.get(show, 2018), tuple(sorted(numbers)), tvdb, specs.get(show)
        )
    return out


def _poster_path(kind: str, t: _Title) -> str | None:
    return None if t.title in lib.NO_POSTER else f"/poster-{kind}-{t.tmdb_id}.jpg"


def overview(title: str) -> str:
    """What the fake TMDB says a film or show is about, by name."""
    return next(
        (str(_details(k, t)["overview"]) for (k, _), t in _titles().items() if t.title == title), ""
    )


def _pick(seed: int, options: tuple, n: int) -> list:
    return [options[(seed + k * 5) % len(options)] for k in range(n)]


def _person(name: str) -> int:
    return 100 + _PEOPLE.index(name)


def _credits(t: _Title) -> dict[str, object]:
    names = _pick(t.tmdb_id, _PEOPLE, 5)
    cast = [
        {
            "id": _person(name),
            "name": name,
            "character": f"{name.split()[0]}'s part",
            "profile_path": f"/person-{_person(name)}.jpg",
            "order": k,
        }
        for k, name in enumerate(names[1:])
    ]
    crew = [{"id": _person(names[0]), "name": names[0], "job": "Director"}]
    return {"cast": cast, "crew": crew}


def _details(kind: str, t: _Title) -> dict[str, object]:
    # TMDB's TV list has no Romance or Thriller, so a show never carries them.
    options = _GENRES if kind == "movie" else tuple(g for g in _GENRES if g[0] in _TV_GENRES)
    first = t.tmdb_id % len(options)
    genres = [
        {"id": g, "name": n} for g, n in (options[first], options[(first + 1) % len(options)])
    ]
    common: dict[str, object] = {
        "id": t.tmdb_id,
        "overview": f"{t.title} follows a few people through one long, quiet season of change.",
        "tagline": "Some things come back.",
        "poster_path": _poster_path(kind, t),
        "backdrop_path": f"/backdrop-{kind}-{t.tmdb_id}.jpg",
        "vote_average": 6.5 + (zlib.crc32(t.title.encode()) % 25) / 10,
        "genres": genres,
        "credits": _credits(t),
        "videos": {"results": []},
    }
    if kind == "movie":
        return {
            **common,
            "title": t.title,
            "release_date": f"{t.year}-05-14",
            "runtime": 96 + t.tmdb_id % 40,
            "release_dates": {
                "results": [
                    {"iso_3166_1": "GB", "release_dates": [{"certification": "12A", "type": 3}]}
                ]
            },
        }
    assert t.seasons is not None
    director = common["credits"]["crew"][0]  # type: ignore[index]
    return {
        **common,
        "name": t.title,
        "first_air_date": f"{t.year}-03-01",
        "last_air_date": f"{t.year + max(t.seasons) - 1}-04-19",
        "episode_run_time": [45],
        "created_by": [{"id": director["id"], "name": director["name"]}],
        "number_of_seasons": len([n for n in t.seasons if n]),
        "seasons": [
            {
                "season_number": n,
                "name": _season_name(n),
                "episode_count": t.spec.episodes(n) if t.spec else _EPISODES,
                "air_date": _season_start(t, n),
                "poster_path": f"/poster-tv-{t.tmdb_id}-{n}.jpg",
            }
            for n in t.seasons
        ],
        "content_ratings": {"results": [{"iso_3166_1": "GB", "rating": "15"}]},
        "external_ids": {"tvdb_id": t.tvdb_id},
    }


def _season_name(n: int) -> str:
    return f"Season {n}" if n else "Specials"


def _season_start(t: _Title, n: int) -> str:
    told = t.spec.unheld.get(n) if t.spec else None
    return told or f"{t.year + max(n, 1) - 1}-03-01"


def _season(t: _Title, n: int) -> dict[str, object]:
    spec = t.spec or lib.Show(t.title, {}, "", year=t.year)
    return {
        "season_number": n,
        "name": _season_name(n),
        "air_date": _season_start(t, n),
        "episodes": [
            {
                "episode_number": e,
                "season_number": n,
                "name": f"Episode {e}",
                "overview": f"Episode {e} of {t.title}'s season {n}.",
                "air_date": aired.isoformat(),
                "runtime": 45,
                "still_path": f"/still-{t.tmdb_id}-{n}-{e}.jpg",
            }
            for e, aired in enumerate(spec.air_dates(n), start=1)
        ],
    }


def _results(
    keep: Callable[[_Title], bool], *, kind: str | None = None, media_type: bool = False
) -> list[dict[str, object]]:
    return [
        {
            "id": t.tmdb_id,
            **({"media_type": k} if media_type else {}),
            "title" if k == "movie" else "name": t.title,
            "release_date" if k == "movie" else "first_air_date": f"{t.year}-03-01",
            "poster_path": _poster_path(k, t),
            "overview": f"{t.title} follows a few people through one long, quiet season of change.",
            "vote_average": 6.5,
        }
        for (k, _), t in _titles().items()
        if (kind is None or k == kind) and keep(t)
    ]


def _page(found: list[dict[str, object]]) -> str:
    return json.dumps({"results": found, "page": 1, "total_pages": 1, "total_results": len(found)})


def answer(path: str, query: dict[str, list[str]]) -> tuple[int, str]:
    """TMDB's status and JSON body for *path* (under /3) and *query*."""
    parts = path.removeprefix("/3").strip("/").split("/")
    titles = _titles()
    if parts[0] in ("movie", "tv") and len(parts) >= 2 and parts[1].isdigit():
        t = titles.get((parts[0], int(parts[1])))
        if t is None:
            return 404, '{"success": false, "status_code": 34}'
        if len(parts) == 2:
            return 200, json.dumps(_details(parts[0], t))
        number = int(parts[3]) if len(parts) == 4 and parts[3].isdigit() else None
        if parts[2] == "season" and t.seasons and number in t.seasons:
            return 200, json.dumps(_season(t, number))
        return 404, '{"success": false, "status_code": 34}'
    if parts[0] == "find" and len(parts) == 2:
        found = [
            {"id": t.tmdb_id, "name": t.title, "first_air_date": f"{t.year}-03-01"}
            for (kind, _), t in titles.items()
            if kind == "tv" and str(t.tvdb_id) == parts[1]
        ]
        return 200, json.dumps({"movie_results": [], "tv_results": found})
    if parts[:2] == ["search", "multi"]:
        words = " ".join(query.get("query", [""])).casefold().split()
        found = _results(
            lambda t: bool(words) and all(w in t.title.casefold() for w in words), media_type=True
        )
        found += [
            {
                "id": 200 + k,
                "media_type": "person",
                "name": name,
                "known_for_department": department,
                "profile_path": f"/person-{200 + k}.jpg",
                "known_for": [{"title": known}] if known else [],
            }
            for k, (name, department, known) in enumerate(lib.PEOPLE_FOUND)
            if words and all(w in name.casefold() for w in words)
        ]
        return 200, _page(found)
    # Rows the home page lists: a real TMDB list is never empty, and the app reads an empty one
    # as TMDB being down.
    if parts in (["trending", "all", "week"], ["movie", "popular"], ["tv", "popular"]) or (
        parts[0] == "discover" and len(parts) == 2
    ):
        kind = parts[1] if parts[0] in ("discover", "trending") else parts[0]
        kind = kind if kind in ("movie", "tv") else None
        found = _results(lambda t: True, kind=kind, media_type=parts[0] == "trending")
        return 200, _page(found)
    if parts[0] == "configuration":
        return 200, '{"images": {"secure_base_url": "https://image.tmdb.org/t/p/"}}'
    return 200, '{"results": [], "page": 1, "total_pages": 0, "total_results": 0}'
