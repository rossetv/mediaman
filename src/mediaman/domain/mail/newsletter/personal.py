"""What one person's weekly mail holds: their next episodes, what they asked for that came and
they have not watched, what is new in the library, and what is trending on TMDB."""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta

from mediaman.domain.engine.api import Engine, EngineError
from mediaman.platform.crypto import mail_tmdb_image_url, sign_poster_url
from mediaman.shared.format import normalise_media_type
from mediaman.shared.time import parse_iso_utc
from mediaman.shared.title_path import title_path

from ._types import Arrived, Trending, UpNext

logger = logging.getLogger(__name__)

#: A show played no later than this is no longer one they are watching.
ACTIVE = timedelta(days=60)
UP_NEXT_MOST = 4
#: A request made longer ago than this before the mail's window is no longer read.
ASKED_LONGEST = timedelta(days=90)
LIBRARY_MOST = 12
TRENDING_MOST = 4


@dataclass(frozen=True, slots=True)
class Person:
    """An account the mail goes to."""

    user_id: int
    username: str
    email: str


@dataclass(frozen=True, slots=True)
class Aired:
    """An episode Sonarr's calendar says came out, with its name."""

    on: date
    title: str


#: Sonarr's calendar, by (TVDB id, season, episode) and by (TMDB id, season, episode).
Calendar = Mapping[tuple[str, int, int, int], Aired]


def _day(value: str | None) -> date | None:
    at = parse_iso_utc(value) if value else None
    return at.date() if at else None


def _poster(rating_key: str | None, base_url: str, secret_key: str) -> str:
    return f"{base_url}{sign_poster_url(rating_key, secret_key)}" if rating_key and base_url else ""


def _url(base_url: str, path: str) -> str:
    return base_url + path if base_url else ""


def knows_taste(conn: sqlite3.Connection, person: Person) -> bool:
    """Whether mediaman knows anything of *person*'s taste: they played or marked anything, here
    or in Plex's own apps, rated a title, answered the check-in or left a note, or had picks made."""
    return (
        conn.execute(
            "SELECT 1 FROM watch_progress WHERE username = :name"
            " UNION ALL SELECT 1 FROM played_titles WHERE username = :name"
            " UNION ALL SELECT 1 FROM plex_plays WHERE username = :name"
            " UNION ALL SELECT 1 FROM user_ratings WHERE user_id = :id"
            " UNION ALL SELECT 1 FROM user_style_choices WHERE user_id = :id"
            " UNION ALL SELECT 1 FROM user_taste_chat WHERE user_id = :id AND role = 'person'"
            " UNION ALL SELECT 1 FROM taste_portraits"
            " WHERE user_id = :id AND COALESCE(note, '') != ''"
            " UNION ALL SELECT 1 FROM user_picks WHERE username = :name LIMIT 1",
            {"name": person.username, "id": person.user_id},
        ).fetchone()
        is not None
    )


def read_engine_calendar(engine: Engine, since: datetime, now: datetime) -> Calendar:
    """``read_calendar`` by the engine: the episodes it fetches that came out from *since* to
    *now*; none when it does not answer."""
    try:
        entries = engine.calendar(since.date(), now.date())
        tvdb_ids = {
            key: title.tvdb_id if (title := engine.title_for("tv", tmdb_id=key.tmdb_id)) else None
            for key in {e.key for e in entries if e.episode is not None}
        }
    except EngineError:
        logger.warning("newsletter.calendar_unavailable", exc_info=True)
        return {}
    found: dict[tuple[str, int, int, int], Aired] = {}
    for entry in entries:
        if entry.episode is None:
            continue
        aired = Aired(entry.date, "")
        season, number = entry.episode.season, entry.episode.number
        found[("tmdb", entry.key.tmdb_id, season, number)] = aired
        if tvdb_id := tvdb_ids.get(entry.key):
            found[("tvdb", tvdb_id, season, number)] = aired
    return found


def read_calendar(
    client: object, since: datetime, now: datetime
) -> dict[tuple[str, int, int, int], Aired]:
    """The episodes Sonarr (*client*, None when it is not set up) says came out from *since* to
    *now*; none when it does not answer: the mail then calls no episode new."""
    if client is None:
        return {}
    try:
        records = client.get_calendar(since.date().isoformat(), now.date().isoformat())  # type: ignore[attr-defined]
    except Exception:  # rationale: a calendar that will not answer must never cost the weekly mail
        logger.warning("newsletter.calendar_unavailable", exc_info=True)
        return {}
    found: dict[tuple[str, int, int, int], Aired] = {}
    for record in records:
        if not isinstance(record, dict):
            continue
        series, season, number = (
            record.get("series"),
            record.get("seasonNumber"),
            record.get("episodeNumber"),
        )
        on = _day(record.get("airDateUtc") if isinstance(record.get("airDateUtc"), str) else None)
        if (
            not isinstance(series, dict)
            or not isinstance(season, int)
            or not isinstance(number, int)
        ):
            continue
        if on is None or not since.date() <= on <= now.date():
            continue
        title = record.get("title")
        aired = Aired(on, title if isinstance(title, str) else "")
        for kind in ("tvdb", "tmdb"):
            show_id = series.get(f"{kind}Id")
            if isinstance(show_id, int) and show_id > 0:
                found[(kind, show_id, season, number)] = aired
    return found


@dataclass(frozen=True, slots=True)
class _Show:
    title: str
    tmdb_id: int | None
    tvdb_id: int | None
    #: (season, episode, rating key), in order.
    episodes: list[tuple[int, int, str]]


def _library_shows(conn: sqlite3.Connection, show_keys: Collection[str]) -> dict[str, _Show]:
    if not show_keys:
        return {}
    rows = conn.execute(
        "SELECT show_rating_key, COALESCE(show_title, title) AS title, tmdb_id, tvdb_id,"
        " season_number, episode_keys FROM media_items"
        " WHERE unlisted = 0 AND show_rating_key IN (SELECT value FROM json_each(?))"
        " AND season_number > 0 AND episode_keys IS NOT NULL",
        (json.dumps(sorted(show_keys)),),
    ).fetchall()
    shows: dict[str, _Show] = {}
    for r in rows:
        show = shows.setdefault(
            r["show_rating_key"], _Show(r["title"], r["tmdb_id"], r["tvdb_id"], [])
        )
        if not (show.tmdb_id and show.tvdb_id):
            show = shows[r["show_rating_key"]] = replace(
                show, tmdb_id=show.tmdb_id or r["tmdb_id"], tvdb_id=show.tvdb_id or r["tvdb_id"]
            )
        try:
            listed = json.loads(r["episode_keys"])
        except ValueError:
            continue
        for e in listed if isinstance(listed, list) else []:
            if isinstance(e, dict) and isinstance(e.get("number"), int) and e.get("key"):
                show.episodes.append((r["season_number"], e["number"], str(e["key"])))
    for show in shows.values():
        show.episodes.sort()
    return shows


def up_next(
    conn: sqlite3.Connection,
    username: str,
    now: datetime,
    since: datetime,
    calendar: Calendar,
    *,
    base_url: str,
    secret_key: str,
) -> list[UpNext]:
    """The next episode of each show *username* played in the last 60 days and has not hidden
    from Continue watching since: the one they began, else the first after the furthest they
    saw. One that came out since *since* first, then the latest played; a show seen to its last
    episode in the library has none."""
    rows = conn.execute(
        "SELECT show_rating_key AS show, rating_key AS episode, updated_at AS at,"
        " watched = 1 OR seen_at IS NOT NULL AS seen, position_s > 0 AS begun"
        " FROM watch_progress WHERE username = :name AND show_rating_key IS NOT NULL"
        " UNION ALL SELECT show_rating_key, rating_key, viewed_at, 1, 0 FROM plex_plays"
        " WHERE username = :name AND show_rating_key IS NOT NULL AND rating_key IS NOT NULL",
        {"name": username},
    ).fetchall()
    dismissed = {
        r["title_key"]: r["dismissed_at"]
        for r in conn.execute(
            "SELECT title_key, dismissed_at FROM watch_dismissed WHERE username = ?", (username,)
        )
    }
    seen: dict[str, dict[str, str]] = {}  # show -> episode -> when
    last: dict[str, tuple[str, str, bool]] = {}  # show -> (when, episode, begun and unseen)
    for r in rows:
        at = r["at"] or ""
        if r["seen"]:
            episodes = seen.setdefault(r["show"], {})
            episodes[r["episode"]] = max(episodes.get(r["episode"], ""), at)
        if r["show"] not in last or at > last[r["show"]][0]:
            last[r["show"]] = (at, r["episode"], bool(r["begun"]) and not r["seen"])
    oldest = (now - ACTIVE).isoformat()
    active = {
        show: held
        for show, held in last.items()
        if held[0] >= oldest and dismissed.get(show, "") < held[0]
    }
    shows = _library_shows(conn, active)
    found: list[tuple[UpNext, str]] = []
    for key, (at, latest, resume) in active.items():
        show = shows.get(key)
        if show is None:
            continue
        keys = [k for *_, k in show.episodes]
        mine = seen.get(key, {})
        furthest = max((i for i, k in enumerate(keys) if k in mine), default=-1)
        place = (
            keys.index(latest)
            if resume and latest in keys
            else next((i for i in range(furthest + 1, len(keys)) if keys[i] not in mine), None)
        )
        if place is None:
            continue
        season, number, episode_key = show.episodes[place]
        aired = next(
            (
                calendar[(kind, show_id, season, number)]
                for kind, show_id in (("tvdb", show.tvdb_id), ("tmdb", show.tmdb_id))
                if show_id and (kind, show_id, season, number) in calendar
            ),
            None,
        )
        before = show.episodes[furthest] if furthest >= 0 else None
        found.append(
            (
                UpNext(
                    title=show.title,
                    url=_url(base_url, title_path(f"show-{key}", show.title, season=season)),
                    play_url=_url(base_url, f"/watch/play/{episode_key}"),
                    poster_url=_poster(key, base_url, secret_key),
                    season=season,
                    number=number,
                    episode_title=aired.title if aired else "",
                    new_on=aired.on if aired and aired.on >= since.date() else None,
                    seen_season=before[0] if before else None,
                    seen_number=before[1] if before else None,
                    seen_on=_day(mine.get(before[2])) if before else None,
                ),
                at,
            )
        )
    found.sort(key=lambda f: (f[0].new_on or date.min, f[1]), reverse=True)
    return [card for card, _ in found[:UP_NEXT_MOST]]


@dataclass(frozen=True, slots=True)
class _Title:
    """A title the library holds: a film, or a show with all its seasons."""

    key: str  # the film's or the show's rating key
    movie: bool
    title: str
    year: int | None
    tmdb_id: int | None
    tvdb_id: int | None
    #: When each season came (a film's is under None).
    added: dict[int | None, str]
    #: The film's own rating key, or the rating keys of the show's seasons' rows.
    items: tuple[str, ...]


def _held(conn: sqlite3.Connection) -> list[_Title]:
    rows = conn.execute(
        "SELECT id, title, show_title, media_type, plex_rating_key, show_rating_key,"
        " season_number, tmdb_id, tvdb_id, year, added_at FROM media_items WHERE unlisted = 0"
    ).fetchall()
    titles: dict[tuple[bool, str], _Title] = {}
    for r in rows:
        movie = normalise_media_type(r["media_type"]) == "movie"
        key = r["plex_rating_key"] if movie else r["show_rating_key"]
        if not key:
            continue
        held = titles.get((movie, key))
        if held is None:
            held = titles[(movie, key)] = _Title(
                key,
                movie,
                r["title"] if movie else (r["show_title"] or r["title"]),
                r["year"],
                r["tmdb_id"],
                r["tvdb_id"],
                {},
                (),
            )
        season = None if movie else r["season_number"]
        held.added[season] = min(held.added.get(season, r["added_at"]), r["added_at"])
        titles[(movie, key)] = replace(
            held,
            tmdb_id=held.tmdb_id or r["tmdb_id"],
            tvdb_id=held.tvdb_id or r["tvdb_id"],
            items=(*held.items, r["id"]),
        )
    return list(titles.values())


def _arrived(
    held: _Title, on: str, trending: Collection[tuple[str, int]], base_url: str, secret_key: str
) -> Arrived:
    kind = "movie" if held.movie else "tv"
    return Arrived(
        title=held.title,
        year=held.year,
        media_type=kind,
        url=_url(
            base_url,
            title_path(
                f"{'movie' if held.movie else 'show'}-{held.key}", held.title, year=held.year
            ),
        ),
        play_url=_url(base_url, f"/watch/play/{held.key}") if held.movie else "",
        poster_url=_poster(held.key, base_url, secret_key),
        arrived_on=_day(on) or date.min,
        trending=bool(held.tmdb_id) and (kind, held.tmdb_id) in trending,
    )


@dataclass(frozen=True, slots=True)
class Library:
    """What the library holds, read once for every person's mail, and what of TMDB's trending
    list (kind, TMDB id) is in it."""

    titles: list[_Title]
    since: datetime
    trending: frozenset[tuple[str, int]]

    def holds(self, media_type: str, tmdb_id: int) -> bool:
        return any(t.tmdb_id == tmdb_id and t.movie == (media_type == "movie") for t in self.titles)

    def new(self, *, base_url: str, secret_key: str) -> list[Arrived]:
        """The titles that came since the last mail, a show for a season new to it, newest first."""
        cards = []
        for held in self.titles:
            on = max(held.added.values())
            at = parse_iso_utc(on)
            if at is not None and at >= self.since:
                cards.append(_arrived(held, on, self.trending, base_url, secret_key))
        cards.sort(key=lambda c: c.arrived_on, reverse=True)
        return cards


def read_library(
    conn: sqlite3.Connection, since: datetime, trending: Iterable[Mapping[str, object]] = ()
) -> Library:
    """The library, and which of TMDB's *trending* answers it holds."""
    titles = _held(conn)
    ids = {(t.get("media_type"), t.get("id")) for t in trending}
    held = {("movie" if t.movie else "tv", t.tmdb_id) for t in titles if t.tmdb_id}
    return Library(titles, since, frozenset(k for k in held if k in ids))


@dataclass(frozen=True, slots=True)
class Asked:
    """What a person asked for that is in the library and they have not watched."""

    new: list[Arrived]  # came since the last mail
    earlier: int
    earlier_since: date | None


def _requests(
    conn: sqlite3.Connection, person: Person, oldest: str
) -> list[tuple[str, int | None, int | None, int | None, str]]:
    """(kind, TMDB id, TVDB id, season, when) of each request the person made at or after
    *oldest*: those the app records with their account, and the notifications of a ready title
    with their name or, made from a mailed link before names were kept, their address alone."""
    found: list[tuple[str, int | None, int | None, int | None, str]] = [
        (r["media_type"], r["tmdb_id"], None, None, r["requested_at"])
        for r in conn.execute(
            "SELECT media_type, tmdb_id, requested_at FROM user_download_requests"
            " WHERE user_id = ? AND requested_at >= ?",
            (person.user_id, oldest),
        )
    ]
    found += [
        (
            "movie" if r["media_type"] == "movie" else "tv",
            r["tmdb_id"],
            r["tvdb_id"],
            r["season_number"],
            r["created_at"],
        )
        for r in conn.execute(
            "SELECT media_type, tmdb_id, tvdb_id, season_number, created_at"
            " FROM download_notifications WHERE gave_up_at IS NULL AND created_at >= :oldest"
            " AND (username = :name"
            " OR (username IS NULL AND email = :email COLLATE NOCASE"
            " AND (SELECT COUNT(*) FROM admin_users WHERE email = :email COLLATE NOCASE) = 1))",
            {"name": person.username, "email": person.email, "oldest": oldest},
        )
    ]
    return found


def _watched(conn: sqlite3.Connection, username: str, held: _Title) -> bool:
    """Whether they played any of it, or marked it seen: of a show, any episode."""
    if held.movie:
        return (
            conn.execute(
                "SELECT 1 FROM watch_progress WHERE username = :name AND rating_key = :key"
                " AND (watched = 1 OR seen_at IS NOT NULL OR position_s > 0)"
                " UNION ALL SELECT 1 FROM plex_plays WHERE username = :name AND rating_key = :key"
                " UNION ALL SELECT 1 FROM played_titles WHERE username = :name"
                " AND media_type = 'movie' AND tmdb_id = :tmdb LIMIT 1",
                {"name": username, "key": held.key, "tmdb": held.tmdb_id or -1},
            ).fetchone()
            is not None
        )
    return (
        conn.execute(
            "SELECT 1 FROM watch_progress WHERE username = :name AND show_rating_key = :key"
            " UNION ALL SELECT 1 FROM plex_plays WHERE username = :name AND show_rating_key = :key"
            " LIMIT 1",
            {"name": username, "key": held.key},
        ).fetchone()
        is not None
    )


def asked(
    conn: sqlite3.Connection,
    person: Person,
    library: Library,
    *,
    base_url: str,
    secret_key: str,
) -> Asked:
    """What *person* asked for in the last ASKED_LONGEST that the library holds since and they
    have not begun, the newest first: a film, a season of a show, or a whole show by when its
    last asked-for part came."""
    came: dict[tuple[bool, str], tuple[_Title, str]] = {}
    oldest = (library.since - ASKED_LONGEST).isoformat()
    for kind, tmdb_id, tvdb_id, season, at in _requests(conn, person, oldest):
        movie = kind == "movie"
        for held in library.titles:
            if held.movie != movie or not (
                (tmdb_id and held.tmdb_id == tmdb_id) or (tvdb_id and held.tvdb_id == tvdb_id)
            ):
                continue
            parts = [on for s, on in held.added.items() if season is None or s == season]
            # What was there before it was asked for did not come for it.
            on = max((p for p in parts if p >= at[:10]), default=None)
            if on is None:
                continue
            ref = (movie, held.key)
            if ref not in came or on > came[ref][1]:
                came[ref] = (held, on)
    new: list[Arrived] = []
    earlier: list[str] = []
    for held, on in came.values():
        if _watched(conn, person.username, held):
            continue
        if (parse_iso_utc(on) or library.since) >= library.since:
            new.append(_arrived(held, on, library.trending, base_url, secret_key))
        else:
            earlier.append(on)
    new.sort(key=lambda c: c.arrived_on, reverse=True)
    return Asked(new, len(earlier), _day(min(earlier)) if earlier else None)


def read_trending(client: object) -> list[dict[str, object]]:
    """TMDB's trending titles this week, from *client* (None when TMDB is not set up)."""
    if client is None:
        return []
    try:
        return list(client.trending())  # type: ignore[attr-defined]
    except Exception:  # rationale: TMDB not answering must never cost the weekly mail
        logger.warning("newsletter.trending_unavailable", exc_info=True)
        return []


def trending(
    answers: Iterable[Mapping[str, object]], library: Library, *, base_url: str, secret_key: str
) -> list[Trending]:
    """The first of TMDB's trending *answers* that the library does not hold."""
    found: list[Trending] = []
    for r in answers:
        if len(found) >= TRENDING_MOST:
            break
        kind, tmdb_id = r.get("media_type"), r.get("id")
        title = r.get("title") or r.get("name")
        if (
            kind not in ("movie", "tv")
            or not isinstance(tmdb_id, int)
            or not isinstance(title, str)
        ):
            continue
        if library.holds(kind, tmdb_id):
            continue
        released = str(r.get("release_date") or r.get("first_air_date") or "")
        year = int(released[:4]) if released[:4].isdigit() else None
        found.append(
            Trending(
                title=title,
                year=year,
                media_type=kind,
                url=_url(base_url, title_path(f"tmdb-{kind}-{tmdb_id}", title, year=year)),
                poster_url=mail_tmdb_image_url(r.get("poster_path"), "w342", secret_key, base_url)
                or "",
            )
        )
    return found


def people(conn: sqlite3.Connection, addresses: Iterable[str]) -> dict[str, Person]:
    """The account of each of *addresses* that is exactly one account's, by address."""
    found: dict[str, Person] = {}
    for address in addresses:
        rows = conn.execute(
            "SELECT id, username, email FROM admin_users WHERE email = ? COLLATE NOCASE",
            (address.strip(),),
        ).fetchall()
        if len(rows) == 1:
            found[address] = Person(rows[0]["id"], rows[0]["username"], rows[0]["email"])
    return found
