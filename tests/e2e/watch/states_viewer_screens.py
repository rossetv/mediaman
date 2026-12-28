"""The states the screens of search, home, long shows and poster cards are looked at in.

Each adds titles of its own after the library's (``prepare``), which are gone after a switch,
and then what a person has done with them (``STATES``). Every title and person is made up.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import sqlite3
from collections.abc import Callable
from datetime import date, timedelta
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from tests.e2e.watch import library as lib

if TYPE_CHECKING:
    from tests.e2e.watch.states import World

_DEFAULT_MOVIES = tuple(lib.MOVIES)
_DEFAULT_SHOWS = tuple(lib.SHOWS)

# --- long_show ---------------------------------------------------------------------------------

_LONG_COUNTS = (
    30,
    24,
    26,
    24,
    22,
    24,
    24,
    24,
    24,
    22,
    24,
    22,
    23,
    24,
    20,
    21,
    22,
    23,
    24,
    20,
    24,
    22,
)
_LONG = "Harbour Watch"
_LONG_SHOWS = (
    lib.Show(
        _LONG,
        dict.fromkeys(range(1, 21), 1.0),
        "2025-01-01",
        year=2005,
        counts=dict(enumerate(_LONG_COUNTS, start=1)),
        here={12: 14},
        unheld={21: "2025-03-03", 22: "2027-02-14"},
    ),
    lib.Show("Night Ferry", {1: 8, 2: 8}, "2025-02-01", year=2023),
    lib.Show("The Tenth Bell", {1: 9}, "2025-03-01", year=2025),
    lib.Show("The Weather Office", {0: 3, 1: 9}, "2025-04-01", year=2024, counts={0: 3}),
    lib.Show(
        "Copperwood",
        dict.fromkeys(range(3, 15), 2.0),
        "2025-05-01",
        year=2009,
        unheld={1: "2009-03-03", 2: "2010-03-03"},
    ),
)
#: show: how many of each season's first episodes have been watched, -1 for all of them
_LONG_WATCHED = {
    _LONG: {**dict.fromkeys(range(1, 7), -1), 7: 11},
    "Night Ferry": {1: -1, 2: 2},
    "The Tenth Bell": {1: 2},
}

# --- search_many -------------------------------------------------------------------------------

_LANTERN_FILMS = (
    ("Lantern", 2014),
    ("Lantern II: Low Tide", 2017),
    ("Lantern III: The Long Dark", 2021),
    ("Lantern Season", 2023),
    ("The Lantern Thief", 2011),
    ("The Last Lantern", 2020),
    ("A Lantern for Winter", 2018),
    ("Lanterns on the Canal", 2009),
    ("Paper Lantern Days", 2015),
    ("Nine Lanterns", 2022),
)
_LANTERN_SHOWS = (("Blue Lantern Motel", 2021), ("Red Lantern Radio", 2013))
# With The Lantern Keepers, evicted in every state, these are the eight only TMDB has.
_LANTERN_OUTSIDE_FILMS = (
    ("Lantern Bay", 2012),
    ("Lantern Hill", 2008),
    ("Lantern & Ash", 2024),
    ("Bone Lantern", 2019),
    ("The Tin Lantern", 1997),
)
_LANTERN_OUTSIDE_SHOWS = (("Lantern House", 2010), ("The Lantern Club", 2022))
_LANTERN_PEOPLE = (
    ("Ivo Lantern", "Editing", "Bone Lantern"),
    ("Marguerite Lanternay", "Acting", "The Glass Orchard"),
)
_ONE_MATCH = ("The Long Meadow", 2016)
_ONE_MATCH_OUTSIDE = (
    "Meadow Lane",
    "Meadow Station",
    "Beneath the Meadow",
    "A Meadow in May",
    "The Meadow Road",
    "Meadowlark Hours",
    "Winter Meadow",
    "Meadow of Glass",
    "The Last Meadow",
)
_DOWNLOADING, _LOOKED_FOR = "Marigold Station", "Marigold Hours"
_ADJECTIVES = ("Amber", "Quiet", "Hollow", "Silver", "Copper", "Distant", "Crooked", "Pale")
_NOUNS = ("Harbour", "Road", "Cellar", "Orbit", "Parade", "Archive", "Signal", "Garden")
# 50 films and 14 shows: more than the 60 one answer holds.
_MANY = tuple(f"Juniper {a} {n}" for a in _ADJECTIVES for n in _NOUNS)
_MANY_FILMS, _MANY_SHOWS = _MANY[:50], _MANY[50:]
_RECENT = (
    "salt and ember",
    "hollow tide",
    "orchard",
    "comedies to watch tonight",
    "quiet engines",
    "lantern",
)

# --- hard_posters ------------------------------------------------------------------------------

#: title: how its poster is drawn (see ``poster``); in the order they stand in the row
_HARD = {
    "Saltlight": "foot",
    "Hollow Hour": "black",
    "The White Room": "white",
    "Carnival of Keys": "busy",
    "Twelve Minutes": "top",
    "The Astonishing Winter Voyage of the Paper Lantern": "three",
    "Letters From Ostrava": "none",
}
_ARRIVED = ("Small Gardens", "A Bridge to Autumn")
_WATCHED, _RATED = "Paper Boats", "The Harbour Choir"
_PART_WHITE, _PART_BLACK = "The White Room II", "Hollow Hour II"
_ARRIVING, _ARRIVING_BARE = "Dead Signal", "Notes From Brno"
_WAITING, _LOOKING = "Perigee", "The Fox at Number Nine"
_NEW_PICK = "Kite Season"

# --- home_rows ---------------------------------------------------------------------------------

#: In every row of home at once.
_EVERYWHERE = "Tidewater Nights"
_NEW_TITLES = (
    "Amber Crossing",
    "The Glass Ledger",
    "Winter Almanac",
    "Borrowed Daylight",
    "The Night Surveyor",
    "Seven Chimneys",
    "Foxglove Hill",
    "The Cartwright Hour",
    "Low Sun",
    "A Map of Small Rooms",
    "The Ferrywoman",
    "Halfway to Mariner",
    "Slate and Thunder",
    "The Kindling Year",
)
_OLDER_PICKS = ("Juniper Court", "The Sandpiper Line", "Candle Ridge", "Nettle Street")


def _film(title: str, added: str, year: int = 2024) -> lib.Movie:
    return lib.Movie(title, 1.0, added, year=year)


def _add_long_show() -> None:
    lib.SHOWS.extend(_LONG_SHOWS)


def _add_search_many() -> None:
    lib.MOVIES.extend(_film(t, "2025-06-01", y) for t, y in (*_LANTERN_FILMS, _ONE_MATCH))
    lib.MOVIES.extend(_film(t, "2025-07-01") for t in _MANY_FILMS)
    lib.SHOWS.extend(lib.Show(t, {1: 1.0}, "2025-06-01", year=y) for t, y in _LANTERN_SHOWS)
    lib.SHOWS.extend(lib.Show(t, {1: 1.0}, "2025-07-01", year=2022) for t in _MANY_SHOWS)
    outside = (*_LANTERN_OUTSIDE_FILMS, *((t, 2018) for t in _ONE_MATCH_OUTSIDE))
    lib.OUTSIDE_MOVIES.extend(_film(t, "", y) for t, y in outside)
    lib.OUTSIDE_MOVIES.extend(_film(t, "", 2026) for t in (_DOWNLOADING, _LOOKED_FOR))
    lib.OUTSIDE_SHOWS.extend(lib.Show(t, {1: 1.0}, "", year=y) for t, y in _LANTERN_OUTSIDE_SHOWS)
    lib.PEOPLE_FOUND.extend(_LANTERN_PEOPLE)


def _add_hard_posters() -> None:
    # The newest, so that they lead New in the library, side by side.
    lib.MOVIES.extend(_film(t, f"2026-12-12T11:{59 - n:02d}:00") for n, t in enumerate(_HARD))
    for title in _ARRIVED:
        lib.MOVIES.append(_film(title, "2026-12-12T07:00:00"))
    for title in (_WATCHED, _RATED, _PART_WHITE, _PART_BLACK):
        lib.MOVIES.append(_film(title, "2026-12-05"))
    outside = (_ARRIVING, _ARRIVING_BARE, _WAITING, _LOOKING, _NEW_PICK)
    lib.OUTSIDE_MOVIES.extend(_film(t, "", 2025) for t in outside)
    lib.NO_POSTER.update(("Letters From Ostrava", _ARRIVING_BARE))


def _add_home_rows() -> None:
    lib.MOVIES.append(_film(_EVERYWHERE, "2026-12-12T09:00:00"))
    lib.MOVIES.extend(
        _film(t, f"2026-12-{10 - n // 2:02d}T12:{n:02d}:00") for n, t in enumerate(_NEW_TITLES)
    )
    lib.OUTSIDE_MOVIES.extend(_film(t, "", 2023) for t in _OLDER_PICKS)


_ADD: dict[str, Callable[[], None]] = {
    "long_show": _add_long_show,
    "search_many": _add_search_many,
    "hard_posters": _add_hard_posters,
    "home_rows": _add_home_rows,
}


def prepare(world: World, name: str) -> None:
    """Make the made-up titles those of state *name*, and drop what the app and the fake TMDB
    hold of the titles before."""
    from mediaman.web.routes.poster import fetch
    from tests.e2e.watch import tmdb

    lib.MOVIES[:] = _DEFAULT_MOVIES
    lib.SHOWS[:] = _DEFAULT_SHOWS
    for added in (lib.OUTSIDE_MOVIES, lib.OUTSIDE_SHOWS, lib.PEOPLE_FOUND, lib.NO_POSTER):
        added.clear()
    if name in _ADD:
        _ADD[name]()
    world.posters = _poster_styles()
    tmdb._titles.cache_clear()
    # A key that had no poster is another title's now.
    fetch._MISSING_POSTERS.clear()
    # TMDB's lists and searches live here for hours, and posters by the key of a title.
    data = Path(os.environ["MEDIAMAN_DATA_DIR"])
    for folder in ("watch_cache/meta", "watch_cache/img", "poster_cache"):
        for entry in (data / folder).glob("*"):
            # The app renames its half-written files into place as this clears: gone is cleared.
            shutil.rmtree(entry) if entry.is_dir() else entry.unlink(missing_ok=True)


def _poster_styles() -> dict[str, str]:
    from tests.e2e.watch import states

    drawn = {**_HARD, _PART_WHITE: "white", _PART_BLACK: "black"}
    return {
        states.movie_key(i): drawn[m.title] for i, m in enumerate(lib.MOVIES) if m.title in drawn
    }


@cache
def poster(style: str, width: int, height: int) -> bytes:
    """A poster that is hard to set words beside: lettered at its foot or its top, black to its
    edges, all white, very busy, or with a title of three lines."""
    from PIL import Image, ImageDraw, ImageFont

    grounds = {"black": "#000000", "white": "#ffffff", "busy": "#7a1f5c"}
    image = Image.new("RGB", (400, 600), grounds.get(style, "#1d4a66"))
    draw = ImageDraw.Draw(image)

    def letters(text: str, y: int, size: int = 62, ink: str = "#ffffff") -> None:
        font = ImageFont.load_default(size=size)
        draw.text((200, y), text, font=font, fill=ink, anchor="mm", stroke_width=1)

    if style == "busy":
        inks = ("#f4b400", "#0f9d8a", "#e8453c", "#f2efe6", "#3b59c9")
        for n in range(240):
            x, y = (n * 71) % 400, (n * 113) % 600
            draw.regular_polygon((x, y, 18 + n % 23), 3 + n % 4, n * 29, fill=inks[n % 5])
        letters("CARNIVAL", 250)
        letters("OF KEYS", 330)
    elif style == "black":
        draw.ellipse((150, 160, 250, 300), fill="#2c2c30")
        letters("HOLLOW", 430)
        letters("HOUR", 500)
    elif style == "white":
        draw.line((200, 220, 200, 290), fill="#111111", width=4)
        letters("the white", 430, 48, "#111111")
        letters("room", 490, 48, "#111111")
    else:
        draw.ellipse((110, 170, 290, 350), fill="#ffd9a0")
        if style == "top":
            letters("TWELVE", 60, 72)
            letters("MINUTES", 140, 72)
        elif style == "three":
            letters("THE ASTONISHING", 440, 36)
            letters("WINTER VOYAGE OF", 490, 36)
            letters("THE PAPER LANTERN", 540, 36)
        else:
            letters("SALT", 500, 72)
            letters("LIGHT", 565, 72)
    out = io.BytesIO()
    image.resize((width, height)).save(out, "JPEG", quality=85)
    return out.getvalue()


def read_titles(conn: sqlite3.Connection, secret_key: str) -> None:
    """What the job that reads the library's titles from TMDB would have kept: their genres and
    casts, which the search box's categories, favourites and people are made of."""
    from mediaman.domain.library.catalog import _title_meta

    conn.commit()
    client = _title_meta._client(conn, secret_key)
    assert client is not None
    for key in _title_meta._due(conn):
        _title_meta._fill_one(conn, client, key, lambda: True)
    _title_meta.clear_held()


# --- what people have done ---------------------------------------------------------------------


def _movie(title: str) -> int:
    return next(i for i, m in enumerate(lib.MOVIES) if m.title == title)


def _user(conn: sqlite3.Connection, name: str) -> int:
    row = conn.execute("SELECT id FROM admin_users WHERE username = ?", (name,)).fetchone()
    return int(row[0])


def _played(conn: sqlite3.Connection, title: str, at: str, done: float, who: str = "amy") -> None:
    from tests.e2e.watch import states

    key = states.keys()[title]
    states._progress(conn, key, None, at, done=done, watched=done >= 1, who=who)
    # What a person's taste is read from names the library's row too.
    conn.execute("UPDATE watch_progress SET media_item_id = ? WHERE rating_key = ?", (key, key))


def _asked(conn: sqlite3.Connection, world: World, title: str, *, here: bool = False) -> None:
    """amy asked for the film *title*: it is on its way, or *here* and she was told."""
    from mediaman.domain.downloads import requested
    from tests.e2e.watch import states

    tmdb, _ = states.title_ids(title)
    assert tmdb is not None
    at = world.now() - timedelta(days=1)
    requested.record(conn, "amy", "movie", tmdb, at)
    # The row of what a person asked for is read from the mail they are owed.
    conn.execute(
        "INSERT INTO download_notifications (email, title, media_type, tmdb_id, service,"
        " notified, created_at, username) VALUES ('', ?, 'movie', ?, 'radarr', ?, ?, 'amy')",
        (title, tmdb, int(here), at.isoformat()),
    )


def _look_for(world: World, title: str) -> None:
    """The engine has searched for the film *title* for two days without luck."""
    from mediaman.domain.engine.api import TitleKey
    from tests.e2e.watch import states

    tmdb, _ = states.title_ids(title)
    assert tmdb is not None
    engine, key = world.engine, TitleKey("movie", tmdb)
    released = world.now().date() - timedelta(days=30)
    engine.know_movie(tmdb, title, year=2026, release_date=released)
    engine.advance(-timedelta(days=2))
    engine.add_title(key)
    for _ in range(19):
        engine.run_searches()
        engine.search_now(key)
    engine.advance(timedelta(days=2, hours=-1))
    engine.run_searches()
    engine.advance(timedelta(hours=1))


def _score(conn: sqlite3.Connection, world: World) -> None:
    """Rotten Tomatoes and IMDb figures for the state's own films, as OMDb would have told."""
    from tests.e2e.watch import states

    for n, film in enumerate((*lib.MOVIES[lib.DEFAULT_MOVIES :], *lib.OUTSIDE_MOVIES)):
        tmdb, _ = states.title_ids(film.title)
        conn.execute(
            "INSERT INTO ratings_cache (tmdb_id, media_type, rt_rating, imdb_rating, fetched_at)"
            " VALUES (?, 'movie', ?, ?, ?)",
            (tmdb, f"{47 + n * 13 % 50}%", f"{6 + n * 7 % 25 / 10:.1f}", world.now().isoformat()),
        )


def _long_show(conn: sqlite3.Connection, world: World) -> None:
    from mediaman.web.repository.library_api import apply_keep_in_tx
    from tests.e2e.watch import states

    j = next(j for j, s in enumerate(lib.SHOWS) if s.title == _LONG)
    # A keep opens a transaction of its own.
    conn.commit()
    states._apply_keep(conn, states.season_key(j, 2), world.now().isoformat())
    until = (world.now() + timedelta(days=30)).isoformat()
    apply_keep_in_tx(
        conn,
        media_id=states.season_key(j, 16),
        action="snoozed",
        execute_at=until,
        now_iso=world.now().isoformat(),
        snooze_label="30",
        new_token="long-show-16",
        audit_detail="Kept for 30 days",
        actor="amy",
    )
    first = date(2026, 9, 1)
    for title, seasons in _LONG_WATCHED.items():
        j = next(j for j, s in enumerate(lib.SHOWS) if s.title == title)
        episodes = [
            (n, e)
            for n, seen in seasons.items()
            for e in range(1, (lib.SHOWS[j].episodes(n) if seen < 0 else seen) + 1)
        ]
        for at, (n, e) in enumerate(episodes):
            # One after another, the last of them on the 11th.
            day = first + timedelta(days=101 * (at + 1) // len(episodes))
            for who in ("amy", "bob"):
                states._progress(
                    conn,
                    f"{states.season_key(j, n)}{e:02d}",
                    states.show_key(j),
                    f"{day.isoformat()}T20:{e:02d}:00",
                    done=1,
                    watched=True,
                    who=who,
                )
        # A season not opened is counted as watched by the library's row of it.
        conn.execute(
            "UPDATE watch_progress SET media_item_id = substr(rating_key, 1, length(rating_key) - 2)"
            " WHERE show_rating_key = ?",
            (states.show_key(j),),
        )


def _search_many(conn: sqlite3.Connection, world: World) -> None:
    from mediaman.web.repository.search_assist import record_search
    from tests.e2e.watch import states

    for n, title in enumerate(m.title for m in _DEFAULT_MOVIES[:8]):
        _played(conn, title, f"2026-12-{n + 1:02d}T20:00:00", 1)
    user = _user(conn, "amy")
    conn.commit()
    for n, phrase in enumerate(_RECENT):
        record_search(conn, user, phrase, world.now() - timedelta(hours=len(_RECENT) - n))
    states._download(world.engine, _DOWNLOADING, 4, 0.4)
    _look_for(world, _LOOKED_FOR)


def _hard_posters(conn: sqlite3.Connection, world: World) -> None:
    from tests.e2e.watch import states

    _score(conn, world)
    for title in _ARRIVED:
        _asked(conn, world, title, here=True)
    _played(conn, _WATCHED, "2026-12-11T21:00:00", 1)
    _played(conn, _PART_WHITE, "2026-12-11T20:00:00", 0.35)
    _played(conn, _PART_BLACK, "2026-12-11T19:00:00", 0.64)
    conn.execute(
        "INSERT INTO user_ratings (user_id, media_type, tmdb_id, level, title, year, updated_at)"
        " VALUES (?, 'movie', ?, 1, ?, 2024, ?)",
        (_user(conn, "amy"), 5000 + _movie(_RATED), _RATED, world.now().isoformat()),
    )
    _look_for(world, _LOOKING)
    for title in (_ARRIVING, _ARRIVING_BARE, _WAITING, _LOOKING):
        _asked(conn, world, title)
    states._download(world.engine, _ARRIVING, 4, 0.42)
    states._download(world.engine, _ARRIVING_BARE, 4, 0.6)
    states._download(world.engine, _WAITING, 4, 0)
    tmdb, _ = states.title_ids(_NEW_PICK)
    assert tmdb is not None
    _pick(conn, _NEW_PICK, tmdb, "2026-12-12", "2026-12-12T06:00:00+00:00")
    # A pick made since her last visit is marked new.
    conn.execute(
        "INSERT INTO recommended_visits (username, visited_at, previous_at) VALUES"
        " ('amy', '2026-12-11T20:00:00+00:00', '2026-12-10T20:00:00+00:00')"
    )


def _pick(conn: sqlite3.Connection, title: str, tmdb: int, batch: str, made: str) -> None:
    values: dict[str, Any] = {
        "username": "amy",
        "title": title,
        "year": 2024,
        "media_type": "movie",
        "tmdb_id": tmdb,
        "description": f"{title}: a story worth your evening.",
        "reason": "Quiet ensemble drama, and you rated the last two of these highly.",
        "because_of": json.dumps(["Brass Sparrow"]),
        "poster_url": f"/poster-movie-{tmdb}.jpg",
        "rt_rating": "84%",
        "imdb_rating": "7.4",
        "batch_id": batch,
        "created_at": made,
    }
    conn.execute(
        f"INSERT INTO user_picks ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",  # nosec B608
        list(values.values()),
    )


def _home_rows(conn: sqlite3.Connection, world: World) -> None:
    from tests.e2e.watch import states

    states._home(conn, world)
    _score(conn, world)
    _played(conn, _EVERYWHERE, "2026-12-12T10:00:00", 0.3)
    _asked(conn, world, _EVERYWHERE, here=True)
    _pick(
        conn,
        _EVERYWHERE,
        5000 + _movie(_EVERYWHERE),
        "2026-12-12",
        "2026-12-12T06:00:00+00:00",
    )
    for title in _OLDER_PICKS:
        tmdb, _ = states.title_ids(title)
        assert tmdb is not None
        _pick(conn, title, tmdb, "2026-12-05", "2026-12-05T06:00:00+00:00")


STATES: dict[str, Callable[[sqlite3.Connection, World], None]] = {
    "long_show": _long_show,  # shows of 22, 14, 2 and 1 seasons, watched in part
    "search_many": _search_many,  # searches with many, one and no matches in the library
    "hard_posters": _hard_posters,  # posters that are hard to set words beside, in one row
    "home_rows": _home_rows,  # every row of home full, one title in all of them
}
