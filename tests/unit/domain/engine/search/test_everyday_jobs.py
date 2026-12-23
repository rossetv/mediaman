"""The everyday jobs of a home, run whole: what the library holds and wants, what the indexers
post, and what is sent to the download client, in order."""

from __future__ import annotations

import itertools
import threading
from collections.abc import Callable
from datetime import timedelta
from typing import NamedTuple, get_args, get_type_hints

import pytest

from mediaman.domain.engine import current, failures, state
from mediaman.domain.engine.api import EpisodeRef, TitleKey
from mediaman.domain.engine.clients import nzbget
from mediaman.domain.engine.clients.base import DownloadClientError, DownloadJob, JobStatus
from mediaman.domain.engine.clients.path_mapping import PathMapper
from mediaman.domain.engine.decide import planner, search_state
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.importing.run import Importer, Result
from mediaman.domain.engine.indexers.newznab import (
    NewznabCredentialsError,
    NewznabIndexerError,
    NewznabNotNzbError,
)
from mediaman.domain.engine.library import namesakes, store
from mediaman.domain.engine.live.engine import LiveEngine
from mediaman.domain.engine.live.runtime import RuntimeParts
from mediaman.domain.media_actions import jobs, swap

from .everyday_home import NOW, Home, Post, post

DAY = timedelta(days=1)


@pytest.fixture
def home(conn, monkeypatch, tmp_path):
    monkeypatch.setenv("MEDIAMAN_ENGINE", "on")
    made = Home(conn, monkeypatch, tmp_path)
    yield made
    made.close()


class Job(NamedTuple):
    #: Puts the title in the home and returns what is searched for.
    library: Callable[[Home], Unit]
    #: What each indexer has posted.
    indexers: tuple[tuple[Post, ...], ...]
    sent: list[str]
    #: How each download ends before the next one is sent.
    ends: tuple[str, ...] = ()
    by: str = "press"


def _show(episodes=1, **fields):
    numbered = tuple((1, n) for n in range(1, episodes + 1))
    return lambda home: Unit("tv", home.show(episodes=numbered, **fields), 1)


def _film(**fields):
    return lambda home: home.film(**fields)


def _ep(n, rest="1080p.WEB-DL.x264-ALPHA", show="Example.Show"):
    return f"{show}.S01E0{n}.{rest}"


def _fm(rest="1080p.BluRay.x264-ALPHA", year=2019):
    return f"Example.Film.{year}.{rest}"


PACK = "Example.Show.S01.1080p.WEB-DL.x264-ALPHA"
E1, E2, E3 = _ep(1), _ep(2), _ep(3)
BRAVO = _ep(1, "1080p.WEB-DL.x264-BRAVO")
FILM = _fm()


def _two_shows(wanted: str):
    def library(home):
        plain = home.show()
        us = home.show("Example Show (US)")
        namesakes.link(home.conn)
        return Unit("tv", {"plain": plain, "us": us}[wanted], 1)

    return library


def _namesakes(home):
    home.show(year=2005)
    wanted = home.show(year=2019)
    namesakes.link(home.conn)
    return Unit("tv", wanted, 1)


def _posted_a_year_off(home):
    unit = home.film()
    home.conn.execute(
        "UPDATE engine_movies SET release_years = '2020' WHERE id = ?", (unit.title_id,)
    )
    home.conn.commit()
    return unit


def _two_films(home):
    home.film(year=1990)
    return home.film(year=2019)


def _film_beside_next_year(home):
    home.film(year=2020)
    return _posted_a_year_off(home)


def _four_k(home):
    profile = home.profile("movie", "WEBDL-2160p")
    return home.film(have=FILM, profile_id=profile)


def _no_dolby_vision(home):
    profile = home.profile("movie", "WEBDL-2160p", dolby_vision_allowed=0)
    return home.film(profile_id=profile)


def _sized(home):
    profile = home.profile("tv", min_mb_per_min=3, max_mb_per_min=60)
    return Unit("tv", home.show(profile_id=profile, runtime_minutes=50), 1)


def _anime(have: str | None = None):
    def library(home):
        series = home.show(
            "Example Anime",
            episodes=((2, 1),),
            series_type="anime",
            episode={"absolute_number": 13},
        )
        if have:
            episode = home.conn.execute("SELECT id FROM engine_episodes").fetchone()["id"]
            store.add_episode_file(
                home.conn, episode, "Season 2/13.mkv", NOW.isoformat(), release_title=have,
                release_group="Subs", quality_name="WEBDL-1080p", quality_known=1,
                size_bytes=1024**3,
            )  # fmt: skip
        return Unit("tv", series, 2)

    return library


def _daily(home):
    series = home.show(
        "Example Tonight",
        aired=NOW - DAY,
        episode={"aired_on": "2026-02-28"},
    )
    return Unit("tv", series, 1)


def _special(monitored: bool):
    def library(home):
        series = home.show(episodes=((0, 1),), episode={"monitored": monitored})
        return Unit("tv", series, 0)

    return library


def _season_under_way(home):
    series = home.show(episodes=((1, 1), (1, 2)))
    store.add_episode(home.conn, series, 1, 3, air_date_utc=(NOW + 7 * DAY).isoformat())
    return Unit("tv", series, 1)


def _anime_post(number, version="", group="Subs"):
    return f"[{group}] Example Anime - {number}{version} (1080p) [WEB-DL]"


def _xfail(reason: str):
    return pytest.mark.xfail(strict=True, reason=reason)


def _job(name: str, job: Job, *marks):
    return pytest.param(job, id=name, marks=marks)


JOBS = [
    _job("old season asked: the pack first", Job(_show(3), ((
        post(PACK, gb=20), post(E1), post(E2), post(E3),
        post("Example.Show.S01.720p.WEB-DL.x264-ALPHA", gb=12),
        post("Another.Show.S01.1080p.WEB-DL.x264-ALPHA", gb=20),
    ),), [PACK])),
    _job("old season, the pack too poor: the episodes", Job(_show(3), ((
        post("Example.Show.S01.480p.DVDRip.x264-ALPHA", gb=6), post(E1), post(E2), post(E3),
    ),), [E1, E2, E3])),
    _job("4K wanted, an upscale on offer: the true 1080p", Job(
        lambda home: home.film(profile_id=home.profile("movie", "Bluray-2160p")),
        ((post(_fm("2160p.AI.Upscale.BluRay.x265-BRAVO"), gb=20), post(FILM, gb=10)),), [FILM])),
    _job("a post that is a program: never sent", Job(_film(), ((
        post(FILM + ".exe", gb=8),
    ),), [])),
    _job("film only as a cam: wait", Job(_film(), ((
        post(_fm("CAM.x264-ALPHA")), post(_fm("1080p.TELESYNC.x264-BRAVO")),
    ),), [])),
    _job("password-locked post: the next copy", Job(_show(), (
        (post(E1, gb=2), post(BRAVO)),
        (post(E1, gb=2),),
    ), [E1, BRAVO], ends=("Unpack failed: wrong password",))),
    _job("missing articles: another group", Job(_show(), ((
        post(E1, gb=2), post(E1, gb=1.9, hours=5), post(BRAVO, hours=8),
    ),), [E1, BRAVO], ends=("Health check failed",))),
    _job("fake post: block it, also under another name", Job(_show(year=2024), ((
        post(E1, gb=2), post("Example.Show.2024.S01E01.1080p.WEB-DL.x264-ALPHA", gb=2, hours=40),
        post(BRAVO),
    ),), [E1, BRAVO], ends=(failures.NO_VIDEO,))),
    _job("a dub nobody asked for: the original", Job(_film(original_language="en"), ((
        post(_fm("GERMAN.1080p.BluRay.x264-BRAVO"), gb=12), post(FILM, gb=8),
    ),), [FILM])),
    _job("only a dub nobody asked for: nothing", Job(_film(original_language="en"), ((
        post(_fm("GERMAN.1080p.BluRay.x264-BRAVO"), gb=12),
    ),), [])),
    _job("no language in the name: taken", Job(_film(original_language="en"), ((
        post(FILM, gb=8),
    ),), [FILM])),
    _job("MULTi release: taken", Job(_film(original_language="en"), ((
        post(_fm("MULTi.1080p.BluRay.x264-ALPHA"), gb=8),
    ),), [_fm("MULTi.1080p.BluRay.x264-ALPHA")])),
    _job("show and its US namesake: no country means the plain one", Job(_two_shows("plain"), ((
        post(_ep(1, show="Example.Show.US"), gb=3), post(E1),
    ),), [E1])),
    _job("show and its US namesake: the country decides", Job(_two_shows("us"), ((
        post(E1, gb=3), post(_ep(1, show="Example.Show.US")),
    ),), [_ep(1, show="Example.Show.US")])),
    _job("name with no year: the one that says it first", Job(_namesakes, ((
        post(E1, gb=3), post(_ep(1, show="Example.Show.2019")),
    ),), [_ep(1, show="Example.Show.2019")])),
    _job("two films of one name: the year decides", Job(_two_films, ((
        post(_fm(year=1990), gb=12), post(FILM, gb=8),
    ),), [FILM])),
    _job("film posted a year off, no other such film: taken", Job(_posted_a_year_off, ((
        post(_fm(year=2020), gb=8),
    ),), [_fm(year=2020)])),
    _job("film posted a year off, another film has it: left", Job(_film_beside_next_year, ((
        post(_fm(year=2020), gb=8),
    ),), [])),
    _job("PROPER replaces the same quality", Job(_film(have=FILM), ((
        post(_fm("PROPER.1080p.BluRay.x264-BRAVO"), gb=8),
    ),), [_fm("PROPER.1080p.BluRay.x264-BRAVO")], by="feed")),
    _job("REPACK of another group is left", Job(_film(have=FILM), ((
        post(_fm("REPACK.1080p.BluRay.x264-BRAVO"), gb=8),
    ),), [], by="feed")),
    _job("REPACK of the same group replaces", Job(_film(have=FILM), ((
        post(_fm("REPACK.1080p.BluRay.x264-ALPHA"), gb=8),
    ),), [_fm("REPACK.1080p.BluRay.x264-ALPHA")], by="feed")),
    _job("a better copy posted later: from the feed", Job(
        _film(have=_fm("720p.HDTV.x264-ALPHA")), ((post(FILM, gb=8),),), [FILM], by="feed")),
    _job("a better copy posted long ago: from the rare look", Job(
        _film(have=_fm("720p.HDTV.x264-ALPHA")), ((post(FILM, gb=8),),), [FILM], by="due")),
    _job("1080p there, 4K wanted: replaced", Job(_four_k, ((
        post(_fm("2160p.WEB-DL.H265-ALPHA"), gb=20),
    ),), [_fm("2160p.WEB-DL.H265-ALPHA")], by="feed")),
    _job("file at the cutoff: left", Job(_film(have=_fm("1080p.WEB-DL.x264-ALPHA")), ((
        post(FILM, gb=12),
    ),), [], by="feed")),
    _job("Dolby Vision not wanted: the HDR copy", Job(_no_dolby_vision, ((
        post(_fm("2160p.WEB-DL.DV.H265-ALPHA"), gb=22),
        post(_fm("2160p.WEB-DL.HDR.H265-BRAVO"), gb=20),
    ),), [_fm("2160p.WEB-DL.HDR.H265-BRAVO")])),
    _job("too large or too small: refused", Job(_sized, ((
        post(E1, gb=0.05), post(_ep(1, "1080p.WEB-DL.x264-HUGE"), gb=40), post(BRAVO, gb=2),
    ),), [BRAVO])),
    _job("anime by its absolute number", Job(_anime(), ((
        post(_anime_post(12)), post(_anime_post(13)),
    ),), [_anime_post(13)])),
    _job("anime v2 of the same group replaces", Job(_anime(_anime_post(13)), ((
        post(_anime_post(13, "v2")),
    ),), [_anime_post(13, "v2")], by="feed")),
    _job("anime v2 of another group is left", Job(_anime(_anime_post(13)), ((
        post(_anime_post(13, "v2", "Other")),
    ),), [], by="feed")),
    _job("daily show by its date", Job(_daily, ((
        post("Example.Tonight.2026.02.27.1080p.WEB.h264-ALPHA"),
        post("Example.Tonight.2026.02.28.1080p.WEB.h264-ALPHA"),
    ),), ["Example.Tonight.2026.02.28.1080p.WEB.h264-ALPHA"])),
    _job("a special that is wanted", Job(_special(True), ((
        post("Example.Show.S00E01.1080p.WEB-DL.x264-ALPHA"),
    ),), ["Example.Show.S00E01.1080p.WEB-DL.x264-ALPHA"])),
    _job("a special nobody wants", Job(_special(False), ((
        post("Example.Show.S00E01.1080p.WEB-DL.x264-ALPHA"),
    ),), [])),
    _job("double episode counts for both", Job(_show(2), ((
        post("Example.Show.S01E01E02.1080p.WEB-DL.x264-ALPHA", gb=3), post(E2),
    ),), ["Example.Show.S01E01E02.1080p.WEB-DL.x264-ALPHA"])),
    _job("season pack and episodes on offer: never both", Job(_show(2), ((
        post(E1, gb=2), post(PACK, gb=8), post(E2, gb=2),
    ),), [PACK])),
    _job("pack of a season half there: the missing episodes", Job(
        _show(3, have={1: _ep(1, "1080p.WEB-DL.x264-BRAVO")}),
        ((post(PACK, gb=20), post(E2), post(E3)),), [E2, E3])),
    _job("pack before the season ended: the episodes", Job(_season_under_way, ((
        post(PACK, gb=20), post(E1), post(E2),
    ),), [E1, E2])),
    _job("pack of several seasons: refused", Job(_show(), ((
        post("Example.Show.S01-S02.1080p.WEB-DL.x264-ALPHA", gb=40), post(E1),
    ),), [E1])),
    _job("same post on five indexers: one candidate, never fetched twice", Job(_show(), (
        (post(E1, gb=2), post(BRAVO)),
        *((post(E1, gb=2),),) * 4,
    ), [E1, BRAVO], ends=("Health check failed",))),
    _job("the same dead post posted again: another group goes first", Job(_show(), ((
        post(E1, gb=2), post(E1, gb=1.9, hours=27), post(E1, gb=1.8, hours=51),
        post(BRAVO, hours=80),
    ),), [E1, BRAVO], ends=("Health check failed",))),
]  # fmt: skip


@pytest.mark.parametrize("job", JOBS)
def test_everyday_job(home, job):
    unit = job.library(home)
    for posts in job.indexers:
        home.indexer(*posts)

    {"press": lambda: home.press(unit), "feed": home.poll, "due": home.search_due}[job.by]()
    for reason in job.ends:
        home.fail(reason)

    assert home.client.sent == job.sent


def test_a_film_not_out_yet_is_looked_for_weekly(home):
    home.film(release_date=(NOW + 182 * DAY).isoformat())
    home.indexer()

    assert home.pass_time(14 * DAY) <= 3


def test_a_slow_indexer_holds_nothing_up(home):
    unit = _show()(home)
    slow = home.indexer(post(E1, gb=3))
    slow.hang = threading.Event()
    home.indexer(post(BRAVO))
    try:
        home.press(unit)
    finally:
        slow.hang.set()

    assert home.client.sent == [BRAVO]


def _limited_home(home, limit):
    """An indexer with a daily limit late in the day, when the backlog may use all its part."""
    for n in range(12):
        home.film(f"Missing Film {n}")
    home.now = NOW.replace(hour=23)
    return home.indexer(post(E1), daily_query_limit=limit)


def _reads(indexer):
    """The reads of *indexer*'s feed, as they are made."""
    read = []
    indexer.rss = lambda *_args, **_kwargs: read.append(1) or []
    return read


@pytest.mark.parametrize("limit", [2, 5, 25])
def test_half_of_an_indexers_daily_limit_is_kept_for_presses(home, limit):
    limited = _limited_home(home, limit)
    read = _reads(limited)
    home.search_due()
    home.poll()
    unasked = limited.searched + len(read)
    home.press(_show()(home))

    assert 0 < unasked <= limit // 2
    assert home.client.sent == [E1]


@pytest.mark.parametrize("limit", [2, 5, 10, 100])
def test_the_searches_of_what_is_missing_never_leave_the_feed_unread(home, limit):
    limited = _limited_home(home, limit)
    read = _reads(limited)

    home.search_due()
    home.poll()

    assert read
    assert limited.searched + len(read) <= limit // 2
    # From four a day there is some for both.
    assert bool(limited.searched) == (limit >= 4)


@pytest.mark.parametrize("limit", [2, 3, 5, 100])
def test_presses_never_take_what_the_feed_has_of_the_day(home, limit):
    indexer = home.indexer(daily_query_limit=limit, rss_enabled=True)
    for n in range(limit):
        home.press(home.film(f"Pressed Film {n}"))
    searched, read = indexer.searched, []
    indexer.rss = lambda *_args, **_kwargs: read.append(1) or []

    home.poll()

    assert read and searched + len(read) <= limit
    assert searched >= limit / 2


@pytest.mark.parametrize("unlimited_too", [False, True])
@pytest.mark.parametrize(("limit", "presses"), [(100, 80), (25, 14)])
def test_with_presses_past_their_half_the_waiting_searches_come_to_an_end(
    home, limit, presses, unlimited_too
):
    limited = home.indexer(daily_query_limit=limit, rss_enabled=True)
    for n in range(presses):
        home.press(home.film(f"Pressed Film {n}"))
    unlimited = home.indexer() if unlimited_too else None
    for n in range(3):
        home.film(f"Missing Film {n}")
    for due in planner.due_searches(home.conn, home.now):
        search_state.enqueue(home.conn, due.unit, due.reason, home.now.isoformat())
    before = limited.searched

    ran = list(itertools.islice(iter(home.parts[0].run_next, None), 50))

    assert len(ran) < 50
    assert limited.searched - before < limit - presses
    # Without a limit, each search asks a few times at most.
    assert unlimited is None or unlimited.searched < 20


@pytest.mark.parametrize("limit", [4, 5, 7])
def test_a_limit_of_a_few_searches_still_finds_what_is_missing(home, limit):
    films = [f"Old.Film.{n}.2019.1080p.WEB-DL.x264-ALPHA" for n in range(6)]
    indexer = home.indexer(
        *(post(name, gb=8, hours=24 * 300) for name in films),
        daily_query_limit=limit,
        rss_enabled=True,
    )
    indexer.rss = lambda *_args, **_kwargs: []
    for n in range(6):
        home.film(f"Old Film {n}")
    home.now = NOW.replace(hour=0)

    for _ in range(6 * 24):
        home.search_due()
        home.poll()
        home.now += timedelta(hours=1)

    assert sorted(home.client.sent) == films


@pytest.mark.parametrize(("limit", "unasked"), [(2, 1), (5, 2), (8, 4)])
def test_half_of_the_daily_downloads_is_kept_for_presses(home, limit, unasked):
    home.indexer(
        *(post(f"Missing.Film.{n}.2019.1080p.WEB-DL.x264-ALPHA", gb=8) for n in range(10)),
        daily_grab_limit=limit,
    )
    for n in range(10):
        home.film(f"Missing Film {n}")
    home.search_due()
    by_itself = len(home.client.sent)
    home.press(home.film("Missing Film 9"))

    assert by_itself == unasked
    assert len(home.client.sent) == unasked + 1


@pytest.mark.parametrize(
    "limits", [{"daily_grab_limit": 1}, {"daily_query_limit": 1, "rss_enabled": False}]
)
def test_a_limit_of_one_is_still_used_without_anyone_pressing(home, limits):
    home.indexer(
        *(post(f"Missing.Film.{n}.2019.1080p.WEB-DL.x264-ALPHA", gb=8) for n in range(2)),
        **limits,
    )
    for n in range(2):
        home.film(f"Missing Film {n}")

    home.pass_time(timedelta(hours=11))
    assert len(home.client.sent) == 1

    home.pass_time(timedelta(days=1))
    assert len(home.client.sent) == 2


def test_with_the_days_downloads_spent_what_is_missing_waits_for_the_next_day(home):
    indexer = home.indexer(
        *(post(f"Missing.Film.{n}.2019.1080p.WEB-DL.x264-ALPHA", gb=8) for n in range(10)),
        daily_grab_limit=4,
    )
    for n in range(10):
        home.film(f"Missing Film {n}")

    home.pass_time(timedelta(hours=11))

    assert (len(home.client.sent), indexer.searched) == (2, 2)
    ended = {r[0] for r in home.conn.execute("SELECT outcome FROM engine_search_jobs")}
    assert "not_fetched" not in ended

    home.pass_time(timedelta(hours=3))
    assert len(home.client.sent) == 4


def test_a_copy_held_back_for_presses_is_not_told_as_one_that_could_not_be_fetched(home):
    first, held = (post(f"Missing.Film.{n}.2019.1080p.WEB-DL.x264-ALPHA", gb=8) for n in range(2))
    spent = home.indexer(first, held, daily_grab_limit=2)
    home.indexer()
    home.film("Missing Film 0")
    home.search_due()
    searched = spent.searched
    unit = home.film("Missing Film 1")

    home.search_due()

    assert spent.searched == searched and home.client.sent == [first.name]
    ended = {r[0] for r in home.conn.execute("SELECT outcome FROM engine_search_jobs")}
    assert "not_fetched" not in ended
    home.press(unit)
    assert home.client.sent == [first.name, held.name]


def test_a_fetch_the_indexer_never_served_is_no_download_of_its_day(home):
    indexer = home.indexer(
        *(post(f"Missing.Film.{n}.2019.1080p.WEB-DL.x264-ALPHA", gb=8) for n in range(6)),
        daily_grab_limit=4,
    )
    for n in range(6):
        home.film(f"Missing Film {n}")
    indexer.nzb_error = NewznabNotNzbError("not an NZB")
    home.search_due()
    assert home.client.sent == []

    indexer.nzb_error = None
    home.status.clear(indexer.id)
    home.now += timedelta(hours=6)
    home.search_due()

    assert len(home.client.sent) == 2


def test_a_pressed_download_on_a_full_disk_gets_its_room_however_much_was_pressed(home):
    home.indexer(post(E1), daily_query_limit=25)
    home.press(_show()(home))  # its download stays under way, so a check may draw on presses
    for n in range(7):
        home.press(home.film(f"Pressed Film {n}"))
    old = home.film("Old Film")
    (tmdb,) = home.conn.execute(
        "SELECT tmdb_id FROM engine_movies WHERE id = ?", (old.title_id,)
    ).fetchone()

    home.parts[0].can_redownload(TitleKey("movie", tmdb))  # raises when it may not ask


def test_an_expired_account_is_left_alone_while_the_others_go_on(home):
    unit = _show(2)(home)
    expired = home.indexer()
    expired.error = NewznabCredentialsError("Account suspended")
    home.indexer(post(E1))

    home.press(unit)

    assert home.client.sent == [E1]
    assert home.status.get(expired.id).failure_count > 0


@pytest.mark.parametrize("down", [False, True], ids=["every indexer empty", "every indexer down"])
def test_nothing_to_be_had_is_looked_for_again(home, down):
    unit = _show()(home)
    indexer = home.indexer(post(E1, hours=0 if down else -2))
    indexer.error = NewznabIndexerError("down") if down else None

    home.press(unit)
    assert home.client.sent == []
    indexer.error = None
    home.pass_time(2 * DAY)

    assert home.client.sent == [E1]


def test_a_download_client_that_is_down_gets_it_when_it_is_back(home):
    unit = _show()(home)
    home.indexer(post(E1))
    home.client.down = True

    home.press(unit)
    assert home.client.sent == []
    home.client.down = False
    home.parts[2].resend_waiting()

    assert home.client.sent == [E1]


class _NoAnswer:
    def __getattr__(self, name):
        def ask(*_args, **_kwargs):
            raise DownloadClientError("no answer")

        return ask


def _engine(home, monkeypatch):
    """The engine as the app's buttons reach it."""
    # A button's look at the engine asks the saved download client too.
    monkeypatch.setattr(nzbget, "NzbgetClient", lambda *_a, **_k: _NoAnswer())
    runner, _, grabber = home.parts
    engine = LiveEngine(
        RuntimeParts(
            mode="on", connect=lambda: home.conn, runner=runner, grabber=grabber,
            watcher=None, workers=None, client_for=lambda: None,
            mapper=PathMapper([]), slots=home.slots, indexer_status=home.status,
        ),
        clock=home.clock,
    )  # fmt: skip
    monkeypatch.setattr(current, "engine", lambda: engine)
    monkeypatch.setattr(current, "_published", [engine])
    return engine


def test_a_stopped_title_is_left_alone_until_it_is_asked_for_again(home, monkeypatch):
    unit = home.film()
    home.indexer(post(FILM, gb=8))
    engine = _engine(home, monkeypatch)
    home.press(unit)
    tmdb_id = home.conn.execute("SELECT tmdb_id FROM engine_movies").fetchone()["tmdb_id"]
    search_state.enqueue(home.conn, unit, "retry", home.now.isoformat())

    jobs.stop_row(home.conn, jobs.find_row(home.conn, "secret", f"movie-{tmdb_id}"))
    home.run_waiting()
    home.poll()
    home.pass_time(2 * DAY)
    assert home.client.sent == [FILM]

    engine.set_wanted(TitleKey("movie", tmdb_id), True, search=False)
    home.press(unit)
    assert home.client.sent == [FILM, FILM]


def test_a_copy_the_first_indexer_will_not_hand_over_comes_from_the_next(home):
    unit = _show()(home)
    failing = home.indexer(post(E1, gb=2))
    failing.nzb_error = NewznabIndexerError("HTTP 502 from the indexer", 502)
    home.indexer(post(E1, gb=2), post(BRAVO))

    home.press(unit)

    assert home.client.sent == [E1]
    assert home.conn.execute("SELECT COUNT(*) FROM engine_blocklist").fetchone()[0] == 0


def test_a_copy_that_will_not_play_never_comes_back(home, monkeypatch):
    first, second, third = E1, BRAVO, _ep(1, "1080p.WEB-DL.x264-CHARLIE")
    home.show(have={1: first})
    home.indexer(post(first, gb=3), post(second, gb=2), post(third))
    engine = _engine(home, monkeypatch)
    tmdb_id = home.conn.execute("SELECT tmdb_id FROM engine_series").fetchone()["tmdb_id"]
    key = TitleKey("tv", tmdb_id)
    ids = engine.ids_of(key)
    episode = ids.episodes[EpisodeRef(1, 1)]
    home.conn.execute(
        "INSERT INTO media_items (id, title, media_type, season_number, plex_library_id,"
        " plex_rating_key, tmdb_id, added_at, file_path, file_size_bytes) VALUES"
        " ('210', 'Example Show', 'tv_season', 1, 1, '210',"
        " ?, ?, '/m', 1)",
        (tmdb_id, NOW.isoformat()),
    )
    home.conn.commit()
    ticks = itertools.count()
    monkeypatch.setattr(swap, "now_utc", lambda: NOW + timedelta(seconds=next(ticks)))
    monkeypatch.setattr(swap, "_running", set())

    def playing(*_args):
        file = engine.files_of(key, 1)[0]
        return swap._File(0, file.path, None)

    monkeypatch.setattr(swap, "_plex_file", playing)

    # The swap's own word for a show.
    _, shows = get_args(get_type_hints(swap.Swap)["service"])

    def wont_play():
        swap.press(
            home.conn,
            swap.Pressed(
                rating_key="210", username="someone", name="Example Show", media_id="210",
                section_id="1", service=shows, arr_id=ids.title, episode_id=episode,
                height=1080, dolby_vision=False,
            ),
        )  # fmt: skip
        swap.run(home.conn, "secret", "210", follow=False)

    def lands():
        # No importer runs here: the download is booked as the new file.
        name = home.client.sent[-1]
        store.add_episode_file(
            home.conn, episode, f"Season 1/{name}.mkv", NOW.isoformat(), release_title=name,
            quality_name="WEBDL-1080p", quality_known=1, size_bytes=2 * 1024**3,
        )  # fmt: skip
        home.conn.execute("UPDATE engine_grab_items SET active = 0")
        home.conn.execute("UPDATE engine_grabs SET state = 'imported'")
        home.conn.execute("UPDATE title_swaps SET step = 'done'")
        home.conn.commit()

    wont_play()
    lands()
    wont_play()

    assert home.client.sent == [second, third]


@pytest.mark.parametrize("tags", ["VOSTFR.", ""], ids=["french subtitles", "plain"])
def test_another_copy_asked_for_is_had_even_where_only_a_poor_one_is_left(home, tags):
    film = home.film(have=_fm("720p.WEB-DL.x264-ALPHA"), original_language="en")
    home.indexer(post(_fm(f"{tags}1080p.WEB-DL.x264-BRAVO"), gb=8))
    home.parts[0].retry_later(film, frozenset({film.title_id}))
    home.run_waiting()
    assert len(home.client.sent) == 1


@pytest.mark.parametrize(
    ("original", "asked", "stored", "file", "sent"),
    [
        ("ja", None, '["en"]', "", False),
        ("ja", None, "[]", "", False),
        ("fr", None, '["en"]', "English.Dubbed.", False),
        ("fr", None, '["unknown"]', "DUBBED.", False),
        ("en", None, '["de"]', "GERMAN.", True),
        (None, "en", '["de"]', "GERMAN.", True),
    ],
    ids=[
        "english kept",
        "nothing stored",
        "french film, english file",
        "french film, bare dub",
        "german replaced",
        "no original",
    ],
)
def test_a_file_at_the_installed_cutoff_goes_for_its_language_only_where_that_is_foreign(
    home, original, asked, stored, file, sent
):
    rules = home.profile("movie", "Bluray-1080p", preferred_language=asked)
    home.film(
        have=_fm(f"{file}1080p.WEB-DL.x264-ALPHA"), original_language=original, profile_id=rules
    )
    home.conn.execute("UPDATE engine_movie_files SET languages = ?", (stored,))
    home.conn.commit()
    untagged = _fm("1080p.WEB-DL.x265-BRAVO")
    home.indexer(post(untagged, gb=1.5))

    home.poll()

    assert home.client.sent == ([untagged] if sent else [])


@pytest.mark.parametrize(
    ("title", "file", "stored", "offered", "sent"),
    [
        ("Learning German", "Learning.German.1080p", "[]", "1080p", False),
        ("Learning German", "Learning.German.1080p", '["de"]', "1080p", False),
        ("Pilot", "1080p", '["de"]', "1080p", False),
        ("Learning German", "Learning.German.720p", "[]", "Learning.German.1080p", True),
        ("Pilot", "FRENCH.1080p", "[]", "1080p", True),
    ],
    ids=[
        "title read as a language",
        "title stored as a language",
        "stored language the name does not say",
        "title, better picture",
        "truly foreign",
    ],
)
def test_an_episode_goes_for_its_language_only_where_its_name_and_not_its_title_says_so(
    home, title, file, stored, offered, sent
):
    home.show(
        have={1: f"Example.Show.S01E01.{file}.WEB-DL.x264-ALPHA"},
        episode={"title": title},
        original_language="en",
        # The file is below the cutoff: at it, none is replaced for its language.
        profile_id=home.profile("tv", "Bluray-1080p"),
    )
    home.conn.execute("UPDATE engine_episode_files SET languages = ?", (stored,))
    home.conn.commit()
    copy = f"Example.Show.S01E01.{offered}.WEB-DL.x265-BRAVO"
    home.indexer(post(copy, gb=0.7))

    home.poll()

    assert home.client.sent == ([copy] if sent else [])


@pytest.mark.parametrize(("gb", "fetched"), [(0.1, False), (1.5, True)])
def test_a_trailer_posted_as_an_episode_is_stopped_by_its_size_or_its_length(
    home, tmp_path, monkeypatch, gb, fetched
):
    monkeypatch.setenv("MEDIAMAN_DELETE_ROOTS", str(tmp_path))
    series = home.show(episode={"title": "The Harbour"}, runtime_minutes=45)
    name = "Example.Show.S01E01.Trailer.1080p.WEB-DL.H.264-GRP"
    home.indexer(post(name, gb=gb))
    home.press(Unit("tv", series, 1))
    assert home.client.sent == ([name] if fetched else [])
    if not fetched:
        return

    # A trailer large enough to pass for an episode is told by how long it runs once it is here.
    folder = tmp_path / "tv" / ".mediaman-incoming" / "mm-tv" / "job"
    folder.mkdir(parents=True)
    (folder / f"{name}.mkv").write_bytes(b"new video")
    (grab,) = home.conn.execute("SELECT id, tracking_id FROM engine_grabs").fetchall()
    state.set_grab_state(home.conn, grab["id"], "completed", home.now.isoformat())
    importer = Importer(
        lambda: home.conn,
        clock=lambda: home.now.isoformat(),
        read=lambda _path: 120.0,
        next_release=lambda unit: home.parts[0].retry_next(unit, asked=False),
    )
    job = DownloadJob(
        client_id="1", tracking_id=grab["tracking_id"], name="job", status=JobStatus.COMPLETED,
        category="mm-tv", total_bytes=0, remaining_bytes=0, in_history=True,
    )  # fmt: skip
    assert importer.import_job(job, str(folder)).result is not Result.IMPORTED
    assert store.list_episodes(home.conn, series)[0]["file_id"] is None
