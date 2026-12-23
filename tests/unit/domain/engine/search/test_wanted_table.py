"""Made-up releases and the copy a person would want of them, through search, choice and grab.

One case a line in wanted.json. ``first`` is what one look takes, ``then`` what follows after that
download dies, and ``never`` what must not be taken then; a post is told by its place, from 1.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from mediaman.domain.engine import failures, state
from mediaman.domain.engine.decide import search_state
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.library import namesakes, store
from mediaman.domain.engine.search import runner
from mediaman.platform.db import init_db

from . import everyday_home as eh

NOW = datetime(2026, 12, 23, 12, tzinfo=UTC)
CASES = json.loads((Path(__file__).parent / "wanted.json").read_text())
D = date.fromisoformat

#: Cases the engine gets wrong today, by why; a mended one fails until it is taken off its line.
MISSES = {
    case: why
    for why, cases in {
        "a dub nobody asked for is taken": "L1 L5 L25",
        "a dub nobody asked for is the next pick": "L4 L18 L19 L21 L22 L23 L26 L29",
        "an English dub of a foreign original is taken": "F23 L7 N16",
        "a German title with no language word is taken as the original": "L24",
        "a German dub of a season is taken": "S29",
        "a better picture goes before the wished language": "L6 L10 L16 L27",
        "MULTi goes before the plain copy for its size alone": "L3",
        "a copy with French subtitles goes before a plain one": "L12",
        "Dolby Vision without HDR10 goes before HDR10": "F25",
        "an enormous 1080p file is taken first": "F7",
        "a starved 4K copy is taken first": "F13",
        "a starved copy is the next pick": "S28 S30",
        "an AI upscale is taken for a real 4K copy": "F12 N20",
        "a program posing as a film is taken": "F14",
        "a post that needs a password is fetched": "F15",
        "a web copy is taken days after the cinema opening": "F4",
        "a failed release posted again with a poster's tail is taken": "L17 W2",
        "a pack that holds an episode already here is refused": "S5 S6",
        "a pack that holds an episode not asked for is refused": "S4 S14 S15",
        "the name Complete Series is not read": "S11",
        "a pack of several seasons is refused": "S12",
        "a release marked with the show's country is refused as another title": "N3 N4 N5",
        "a years-old post is taken for last night's episode": "N5+alias",
        "another show's old post with the same title is the next pick": "N29",
        "a film name without a year is not read": "F22 N8 N19",
        "a date written with the month's name is not read": "N24",
        "a special is not matched by its title": "N25",
        "a post named with the next episode's title is taken": "S27",
        "untagged anime at 1080p ranks under a 720p web copy": "N17",
        "a raw with no subtitles is the next pick": "N18",
    }.items()
    for case in cases.split()
}


def weekly(first, count, step=7):
    return [(D(first) + timedelta(days=step * i)).isoformat() for i in range(count)]


def yearly(*firsts, count, step=7):
    return {n: weekly(first, count, step) for n, first in enumerate(firsts, 1)}


def weekdays_round(anchor, number, season):
    """A show on every weekday: *anchor* is the day of episode *number*."""
    days, day = [], D(anchor)
    while len(days) < number:
        if day.weekday() < 5:
            days.append(day)
        day -= timedelta(days=1)
    days.reverse()
    day = D(anchor) + timedelta(days=1)
    while day <= D("2026-12-21"):
        if day.weekday() < 5:
            days.append(day)
        day += timedelta(days=1)
    return {season: [d.isoformat() for d in days]}


def only(season, *numbers):
    return {(season, n) for n in numbers}


def whole(*seasons):
    return {(s, None) for s in seasons}


HARROW = yearly("2023-01-05", "2025-09-01", count=8)
PIKE = {1: weekly("2025-05-27", 10)}
BRAMBLE = {1: weekly("2025-10-05", 1) * 2 + weekly("2025-10-12", 6)}
IRON = {1: weekly("2024-04-01", 12)}
GOLD = {s: weekly(f"{2000 + s}-04-01", 45) for s in range(1, 20)}
GOLD |= {20: weekly("2026-02-01", 36), 21: weekly("2026-10-31", 10)}
TOLL = yearly("2015-02-01", "2016-02-01", "2017-02-01", count=10)
DESK = weekdays_round("2026-12-16", 58, 12)

# id: (seasons {number: [air day of each episode]}, wanted {(season, episode or None for all)});
# a case that is not here is a film.
SHOWS = {
    "L27": ({2: weekly("2025-09-01", 8)}, whole(2)),
    "S1": (HARROW | {3: weekly("2026-11-24", 10)}, only(3, 5)),
    "S2": ({2: weekly("2025-09-01", 8)}, whole(2)),
    "S3": (HARROW, only(2, 4)),
    "S4": (TOLL, only(1, 6)),
    "S5": (PIKE, whole(1)),
    "S6": (PIKE, whole(1)),
    "S7": ({4: weekly("2026-12-01", 10)}, whole(4)),
    "S8": ({4: weekly("2026-12-01", 10)}, whole(4)),
    "S10": (yearly(*(f"{y}-07-01" for y in range(2016, 2021)), count=22), whole(2)),
    "S11": (yearly(*(f"{y}-02-01" for y in range(2010, 2014)), count=22), whole(1, 2, 3, 4)),
    "S12": (
        yearly(
            "2019-03-01",
            "2020-03-01",
            "2022-03-01",
            "2023-03-01",
            "2025-06-01",
            "2026-08-01",
            count=10,
        ),
        whole(1, 2, 3, 4, 5, 6),
    ),
    "S13": (yearly("2018-03-01", "2019-03-01", "2021-03-01", count=8), whole(1, 2, 3)),
    "S14": (BRAMBLE, only(1, 1)),
    "S15": (BRAMBLE, only(1, 2)),
    "S16": (BRAMBLE | {2: weekly("2026-11-16", 10)}, only(2, 6)),
    "S17": (BRAMBLE | {2: weekly("2026-11-16", 10)}, only(2, 6)),
    "S18": (PIKE, only(1, 3)),
    "S19": ({1: weekly("2026-11-29", 8)}, only(1, 4)),
    "S20": ({1: weekly("2024-10-01", 6)}, whole(1)),
    "S21": (HARROW, whole(2)),
    "S23": ({5: weekly("2026-12-16", 10)}, only(5, 2)),
    "S24": ({5: weekly("2026-12-08", 10)}, only(5, 3)),
    "S25": ({3: weekly("2026-11-23", 10)}, only(3, 6)),
    "S26": ({1: weekly("2026-11-11", 10)}, only(1, 7)),
    "S27": (HARROW, only(2, 4)),
    "S28": ({1: weekly("2025-03-01", 10)}, whole(1)),
    "S29": (yearly("2021-09-01", "2023-01-01", "2024-03-01", count=6), whole(1, 2, 3)),
    "S30": (yearly(*(f"{y}-03-01" for y in range(2021, 2027)), count=13), only(6, 11)),
    "N1": ({1: weekly("2023-05-01", 8)}, only(1, 1)),
    "N3": ({1: weekly("2012-04-01", 6)}, whole(1)),
    "N4": ({1: weekly("2019-09-01", 22)}, only(1, 3)),
    "N5": (
        yearly("2020-03-01", "2021-03-01", "2022-03-01", count=12) | {4: weekly("2026-10-06", 14)},
        only(4, 12),
    ),
    "N7": ({1: weekly("2026-12-14", 8)}, only(1, 2)),
    "N12": ({1: weekly("2025-07-01", 12), 2: weekly("2026-12-08", 12)}, only(2, 3)),
    "N13": ({1: weekly("2026-11-08", 12)}, only(1, 7)),
    "N14": (IRON, whole(1)),
    "N15": (IRON, whole(1)),
    "N16": (IRON, whole(1)),
    "N17": (GOLD, only(21, 8)),
    "N18": ({1: weekly("2026-11-11", 12)}, only(1, 5)),
    "N20": ({1: weekly("2025-01-05", 12)}, whole(1)),
    "N21": (DESK, only(12, 61)),
    "N23": (DESK, only(12, 58)),
    "N24": (weekdays_round("2026-12-21", 200, 33), only(33, 200)),
    "N25": (
        {0: ["2023-12-25", "2024-12-25", "2025-12-25"], 1: weekly("2025-10-05", 8)},
        only(0, 3),
    ),
    "N26": (
        {0: weekly("2026-09-01", 9, 1), 1: weekly("2024-03-01", 6), 2: weekly("2026-09-01", 6)},
        whole(1, 2),
    ),
    "N29": ({1: weekly("2025-06-01", 8)}, only(1, 1)),
    "W1": ({1: weekly("2019-03-01", 6)}, only(1, 1)),
}
TITLES = {
    ("S1", 3, 5): "Low Water", ("S3", 2, 4): "The Long Door", ("S4", 1, 6): "Rain Date",
    ("S14", 1, 1): "Keys", ("S14", 1, 2): "Locks", ("S15", 1, 1): "Keys", ("S15", 1, 2): "Locks",
    ("S27", 2, 4): "The Long Door", ("S27", 2, 5): "Salt Rooms", ("N1", 1, 1): "Arrivals",
    ("N4", 1, 3): "Pumpkin Money", ("N21", 12, 61): "Mara Quillfeather",
    ("N25", 0, 3): "The Frost Supper", ("N29", 1, 1): "The Well",
}  # fmt: skip
# Files there: (episodes or None for a film, release, GB, HDR)
DISK = {
    "F11": (None, "Marigold.Exit.2026.1080p.WEB-DL.DDP5.1.H.264-NORTH", 5.8, 0),
    "L26": (None, "Undersong.2025.1080p.WEB-DL.DDP5.1.H.264-NORTH", 7.2, 0),
    "S5": (only(1, *range(1, 6)), "Pike.Hollow.S01E0{n}.1080p.WEB-DL.H264-NORTH", 2.8, 0),
    "S6": (only(1, 1), "Pike.Hollow.S01E0{n}.1080p.WEB-DL.H264-NORTH", 2.8, 0),
    "S17": (only(2, 6), "Bramble.Court.S02E06.1080p.WEB.H264-DRAYMN", 3.0, 0),
    "S19": (only(1, 4), "Vermilion.Post.S01E04.1080p.WEB.H264-NORTH", 3.4, 0),
    "S20": (only(1, *range(1, 7)), "Vermilion.Post.S01E0{n}.2160p.WEB-DL.HDR.H265-NORTH", 8.0, 1),
    "S21": (only(2, *range(1, 9)), "Harrow.Street.S02E0{n}.1080p.WEB-DL.H264-NORTH", 3.0, 0),
    "W1": (only(1, 1), "Pelican.Yard.AU.S01E01.1080p.WEB-DL.H264-NORTH", 2.4, 0),
}
# Other titles of the name, as the source tells them.
FILM_NAMESAKES = {  # (title, year, minutes)
    "F20": ("Undertow Lane", 1996, 97),
    "F21": ("Cindermoor", 2022, 121),
    "N27": ("The Ninth Ferryman", 2018, 109),
}
SHOW_NAMESAKES = {  # (title, year, minutes, seasons, episode titles)
    "N1": ("Blackmere", 1998, 25, {1: weekly("1998-03-01", 12)}, {}),
    "N3": ("The Seedshed", 2019, 21, {1: weekly("2019-09-01", 22)}, {}),
    "N4": ("The Seedshed", 2012, 29, {1: weekly("2012-04-01", 6)}, {(1, 3): "Slugs"}),
    "N5": ("Islet Scullery", 2013, 60,
           yearly(*(f"{y}-03-01" for y in range(2013, 2022)), count=14), {}),
    "N29": ("Tansywick", 2017, 51, {1: weekly("2017-03-01", 8)}, {(1, 1): "Pilot"}),
    "W1": ("Pelican Yard", 2021, 44, {1: weekly("2021-03-01", 6)}, {}),
}  # fmt: skip


def release_date(case):
    today = NOW.date()
    said = case.get("digital")
    if said == "unknown":
        said = case["cinema"]
    if said:
        if said in ("today", "yesterday"):
            return today - timedelta(days=said == "yesterday")
        number, unit = said.removeprefix("in ").split()[:2]
        days = int(number) * (7 if unit.startswith("week") else 1)
        return today + timedelta(days=days if said.startswith("in ") else -days)
    oldest = max(age for _, age, _ in case["posts"])
    return min(D(f"{case['year']}-03-01"), today - timedelta(hours=oldest, days=20))


def profile(home, case, kind):
    if case["home"] == "A":
        row = home.conn.execute("SELECT id FROM engine_quality_profiles WHERE kind = ?", (kind,))
        return row.fetchone()[0]
    if case["home"] == "B":
        return home.profile(kind, "Bluray-2160p")
    return home.profile(kind, "Bluray-1080p", preferred_language="en")


def file_fields(release, gb, hdr):
    size = int(gb * 1024**3)
    return {**eh._file(release), "size_bytes": size, "hdr": hdr, "languages": '["en"]'}


def set_up_film(home, case):
    unit = home.film(
        case["title"],
        case["year"],
        profile_id=profile(home, case, "movie"),
        release_date=release_date(case).isoformat(),
        original_language=case["language"],
        runtime_minutes=case["minutes"],
    )
    home.conn.execute(
        "UPDATE engine_movies SET release_years = ? WHERE id = ?",
        (case.get("years", str(case["year"])), unit.title_id),
    )
    for name in case.get("names", []):
        store.add_alias(home.conn, "movie", unit.title_id, name, "tmdb")
    told = []
    if other := FILM_NAMESAKES.get(case["id"]):
        show = namesakes.Show(
            title=other[0], year=other[1], minutes=other[2], tmdb_id=5000, film=True
        )
        told = [namesakes.as_kept(show, ended=False)]
    namesakes.learn_films(home.conn, unit.title_id, told, NOW.isoformat())
    if have := DISK.get(case["id"]):
        store.add_movie_file(
            home.conn, unit.title_id, f"{have[1]}.mkv", NOW.isoformat(), **file_fields(*have[1:])
        )
    return [unit]


def set_up_show(home, case):
    cid = case["id"].removesuffix("+alias")
    seasons, wanted = SHOWS[cid]
    number_ = home._next()
    series = store.add_series(
        home.conn,
        tmdb_id=900 + number_,
        title=case["title"],
        now=NOW.isoformat(),
        profile_id=profile(home, case, "tv"),
        root_folder_id=home._roots["tv"],
        path=f"{case['title']} {number_}",
        year=case["year"],
        status="Ended" if case.get("ended") else "Returning Series",
        original_language=case["language"],
        runtime_minutes=case["minutes"],
        **({"series_type": "anime"} if case.get("anime") else {}),
    )
    absolute, ids = 0, {}
    for season in sorted(seasons):
        for n, day in enumerate(seasons[season], 1):
            absolute += bool(season)
            values = {
                "air_date_utc": day,
                "aired_on": day,
                "title": TITLES.get((cid, season, n)),
                "monitored": (season, n) in wanted or (season, None) in wanted,
            }
            if case.get("anime"):
                values["absolute_number"] = absolute
            if cid == "S26" and n == 7:
                del values["aired_on"]
            ids[season, n] = store.add_episode(home.conn, series, season, n, **values)
    for name in [*case.get("names", []), *([case["alias"]] if "alias" in case else [])]:
        store.add_alias(home.conn, "series", series, name, "tmdb")
    others = []
    if other := SHOW_NAMESAKES.get(cid):
        title, year, minutes, its, told = other
        episodes = {
            (s, n): namesakes.Told(told.get((s, n)), day, None)
            for s, days in its.items()
            for n, day in enumerate(days, 1)
        }
        show = namesakes.Show(
            title=title, year=year, minutes=minutes, episodes=episodes, tmdb_id=5000
        )
        others = [namesakes.as_kept(show, ended=cid != "N5")]
    namesakes.learn(home.conn, series, others, NOW.isoformat())
    if have := DISK.get(cid):
        places, release, gb, hdr = have
        for season, n in sorted(places):
            name = release.format(n=n)
            store.add_episode_file(
                home.conn, ids[season, n], f"Season {season}/{name}.mkv", NOW.isoformat(),
                **file_fields(name, gb, hdr),
            )  # fmt: skip
    if minutes_run := case.get("wrong"):
        # The engine finds by its length that the file is the other show's, as it would at night.
        home.conn.commit()
        folder = Path(store.get_title_path(home.conn, "series", series)) / "Season 1"
        folder.mkdir(parents=True)
        (folder / f"{release.format(n=1)}.mkv").write_bytes(b"the other show")
        namesakes.look_over(home.conn, read=lambda _path: minutes_run * 60.0)
        namesakes.replace_wrong(home.conn)
    return [Unit("tv", series, s) for s in sorted({s for s, _ in wanted})]


def look(home, case, units):
    """A person's press, or for a title that is there the engine's own search and its feed."""
    if case.get("there"):
        home.search_due()
        home.poll()
        return
    for unit in units:
        search_state.enqueue(home.conn, unit, "press", home.now.isoformat())
    home.run_waiting()


def die(home, release, reason="Health check failed"):
    row = home.conn.execute(
        "SELECT id FROM engine_grabs WHERE release_title = ? ORDER BY id DESC", (release,)
    ).fetchone()
    state.set_grab_state(home.conn, row["id"], "downloading", home.now.isoformat())
    failures.release_failed(
        home.conn,
        row["id"],
        reason,
        now=home.now.isoformat(),
        next_release=lambda unit: home.parts[0].retry_next(unit, asked=False),
    )
    home.run_waiting()


def taken(home, case):
    """What one look takes, and what follows when the first of those dies: each post's place."""
    posts = [eh.Post(name, timedelta(hours=age), gb) for name, age, gb in case["posts"]]
    place = {p.name: n for n, p in enumerate(posts, 1)}
    set_up = set_up_show if case["id"].removesuffix("+alias") in SHOWS else set_up_film
    units = set_up(home, case)
    home.conn.commit()
    if case.get("dropped"):
        # The first post was fetched and given up before the others appeared.
        indexer = home.indexer(posts[0])
        look(home, case, units)
        die(home, posts[0].name, case["dropped"])
        indexer.posts = list(posts)
        home.client.sent.clear()
    else:
        home.indexer(*posts)
    look(home, case, units)
    first = list(home.client.sent)
    if first:
        die(home, first[0])
    return [place[n] for n in first], [place[n] for n in home.client.sent[len(first) :]]


def told(case, places):
    return "".join(f"\n    {n}. {case['posts'][n - 1][0]}" for n in places) or " nothing"


@pytest.mark.parametrize(
    "case",
    [
        pytest.param(
            c,
            id=c["id"],
            marks=[pytest.mark.xfail(reason=MISSES[c["id"]], strict=True)]
            if c["id"] in MISSES
            else [],
        )
        for c in CASES
    ],
)
def test_first_pick_right_and_next_pick_right(case, monkeypatch, tmp_path):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    monkeypatch.setattr(eh, "NOW", NOW)
    # A search queued to start at once runs with the waiting ones, on the thread that owns the database.
    monkeypatch.setattr(runner.SearchRunner, "_start_now", lambda self, job_id: None)
    conn = init_db(str(tmp_path / "db"))
    home = eh.Home(conn, monkeypatch, tmp_path)
    try:
        first, then = taken(home, case)
    finally:
        home.close()
        conn.close()
    together = len(case["first"]) > 1
    first_ok = (sorted(first) if together else first) == case["first"]
    next_ok = (not case["then"] or then == case["then"]) and not set(then) & set(case["never"])
    assert first_ok and next_ok, (
        f"\n  posts:{told(case, range(1, len(case['posts']) + 1))}"
        f"\n  wanted first:{told(case, case['first'])}\n  then:{told(case, case['then'])}"
        f"\n  never then:{told(case, case['never'])}"
        f"\n  taken first:{told(case, first)}\n  then:{told(case, then)}"
    )
