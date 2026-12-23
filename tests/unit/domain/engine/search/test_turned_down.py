"""What the quality rules turned down is kept, and listed only while the rules still refuse it."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

import pytest

from mediaman.domain.engine.decide.candidate import build_candidate
from mediaman.domain.engine.decide.specs import evaluate
from mediaman.domain.engine.decide.types import Unit
from mediaman.domain.engine.indexers.newznab import NewznabItem
from mediaman.domain.engine.library import store
from mediaman.domain.engine.search import turned_down
from mediaman.domain.engine.search.context import load_context
from tests.unit.domain.engine.search import test_rss, test_runner

NOW = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)
ISO = NOW.isoformat()
SD = "Example.Show.S01E01.HDTV.x264-GRP"
HD = "Example.Show.S01E01.1080p.WEB-DL.x264-GRP"


def _profile(conn, name, kind, terms="[]") -> int:
    cur = conn.execute(
        "INSERT INTO engine_quality_profiles (name, kind, min_quality, cutoff_quality,"
        " max_quality, refused_terms) VALUES (?, ?, 'HDTV-720p', 'WEBDL-1080p', 'Bluray-1080p', ?)",
        (name, kind, terms),
    )
    conn.commit()
    return int(cur.lastrowid or 0)


@pytest.fixture
def show(conn):
    """A show in library "2", with two episodes of one aired season and none downloaded."""
    conn.execute(
        "INSERT INTO engine_library_settings (plex_library_id, kind, profile_id)"
        " VALUES ('2', 'tv', ?)",
        (_profile(conn, "Example TV", "tv"),),
    )
    series = store.add_series(
        conn, tmdb_id=901, title="Example Show", now=ISO, year=2014, plex_library_id="2",
        runtime_minutes=45,
    )  # fmt: skip
    aired = (NOW - timedelta(days=3)).isoformat()
    for number in (1, 2):
        store.add_episode(conn, series, 1, number, air_date_utc=aired)
    return Unit("tv", series)


@pytest.fixture
def film(conn):
    """A film with rules of its own, which refuse the word "x265"."""
    profile = _profile(conn, "Example film", "movie", '["cam", "x265"]')
    movie = store.add_movie(
        conn, tmdb_id=902, title="Example Film", now=ISO, year=2014, profile_id=profile,
        runtime_minutes=100,
    )  # fmt: skip
    return Unit("movie", movie)


def _note(conn, unit, *names, now=NOW, blocklisted=False):
    """One look at the releases *names*, judged as a search judges them."""
    ctx = load_context(conn, unit, now)
    verdicts = []
    for name in names:
        item = NewznabItem(
            title=name, guid=name, link="https://dl.example.invalid/get", size=700 * 1024**2,
            pubdate=now - timedelta(hours=3), indexer_id=1, categories=(), grabs=None,
            tvdbid=None, imdbid=None, tmdbid=None, tvmazeid=None,
        )  # fmt: skip
        candidate = build_candidate(item, ctx, indexer_priority=1)
        verdicts.append(evaluate(candidate, ctx, blocklisted=blocklisted, free_bytes=None))
    turned_down.note(conn, verdicts, ctx, now)


def _listed(conn, now=NOW):
    return [(i["season"], i["episode"], i["quality"], i["release"]) for i in turned_down.recent(conn, now)]  # fmt: skip


def test_a_release_the_rules_refuse_is_listed_with_the_rule_and_where_to_change_it(conn, show):
    _note(conn, show, SD, HD)

    assert turned_down.recent(conn, NOW) == [
        {"at": ISO, "kind": "tv", "title": "Example Show", "year": 2014, "season": 1,
         "episode": 1, "quality": "SDTV", "size_bytes": 700 * 1024**2, "release": SD,
         "library": "2", "profile_id": None, "rule": "lo", "word": None}
    ]  # fmt: skip


def test_a_title_kept_out_by_its_own_override_is_not_counted_under_the_library(conn, show):
    conn.execute('UPDATE engine_series SET profile_overrides = \'{"refused_terms": ["x264"]}\'')
    conn.commit()
    _note(conn, show, HD)

    [item] = turned_down.kept_out(conn, NOW)["items"]

    assert (item["rule"], item["words"], item["library"]) == ("terms", ["x264"], None)


def test_a_film_with_rules_of_its_own_names_them_and_the_word_that_refused(conn, film):
    name = "Example.Film.2014.1080p.BluRay.X265-GRP"
    _note(conn, film, name)

    [item] = turned_down.recent(conn, NOW)

    assert (item["season"], item["episode"], item["library"]) == (None, None, None)
    assert item["profile_id"] == store.get_movie(conn, film.title_id)["profile_id"]
    assert (item["rule"], item["word"]) == ("terms", "x265")


def test_a_whole_season_is_listed_under_the_season_alone(conn, show):
    _note(conn, show, "Example.Show.S01.HDTV.x264-GRP")

    assert [(i["season"], i["episode"]) for i in turned_down.recent(conn, NOW)] == [(1, None)]


def test_a_double_length_episode_is_judged_by_its_own_length(conn, show):
    conn.execute("UPDATE engine_quality_profiles SET min_mb_per_min = 10")
    conn.execute("UPDATE engine_episodes SET runtime_minutes = 90 WHERE episode_number = 1")
    conn.commit()

    # 700 MB is enough for the show's 45 minutes and too little for this episode's 90.
    _note(conn, show, "Example.Show.S01E01.720p.HDTV.x264-GRP")

    [item] = turned_down.recent(conn, NOW)
    assert item["rule"] == "small"


def test_what_something_other_than_the_rules_kept_out_is_not_kept(conn, show):
    _note(conn, show, SD, blocklisted=True)
    episode = conn.execute("SELECT MIN(id) FROM engine_episodes").fetchone()[0]
    store.add_episode_file(conn, episode, "e01.mkv", ISO, quality_name="WEBDL-1080p")
    conn.commit()
    _note(conn, show, SD, "Example.Show.S01E01.720p.HDTV.x264-GRP")

    assert conn.execute("SELECT COUNT(*) FROM turned_down").fetchone()[0] == 0


def test_a_look_with_nothing_to_keep_writes_nothing(conn, show):
    before = conn.total_changes

    _note(conn, show, HD)

    assert conn.total_changes == before


def test_a_release_the_rules_would_now_take_is_no_longer_listed(conn, show):
    _note(conn, show, SD)

    conn.execute("UPDATE engine_quality_profiles SET min_quality = 'SDTV'")
    conn.commit()

    assert turned_down.recent(conn, NOW) == []


def test_another_release_of_one_quality_replaces_the_one_kept(conn, show):
    _note(conn, show, SD)
    later = NOW + timedelta(hours=1)
    _note(conn, show, "Example.Show.S01E01.HDTV.x264-OTHER", now=later)

    assert _listed(conn, later) == [(1, 1, "SDTV", "Example.Show.S01E01.HDTV.x264-OTHER")]


def test_old_rows_go_with_the_next_write(conn, show):
    _note(conn, show, SD, now=NOW - timedelta(days=20))
    assert _listed(conn) == [], "a row two weeks old is not of late"

    _note(conn, show, "Example.Show.S01E02.HDTV.x264-GRP")

    assert conn.execute("SELECT COUNT(*) FROM turned_down").fetchone()[0] == 1


def test_copies_of_what_is_here_push_out_none_of_what_is_missing(conn, show):
    _note(conn, show, SD)
    conn.executemany(
        "INSERT INTO turned_down VALUES ('tv', ?, 2, ?, 'SDTV', 'r', 1, 45, 0, '[]', ?)",
        [(show.title_id, number, ISO) for number in range(40)],
    )
    later = NOW + timedelta(hours=1)

    _note(conn, show, "Example.Show.S01E02.HDTV.x264-GRP", now=later)

    assert (1, 1, "SDTV", SD) in _listed(conn, later)


def test_no_title_leaves_the_count_for_the_copies_of_others(conn, show):
    profile = _profile(conn, "Example film", "movie")
    for number in range(1, 301):
        film = store.add_movie(
            conn, tmdb_id=number, title=f"Film {number}", now=ISO, profile_id=profile
        )
        conn.executemany(
            "INSERT INTO turned_down VALUES ('movie', ?, -1, -1, ?, 'r', 1, 100, 0, '[]', ?)",
            [(film, quality, ISO) for quality in ("SDTV", "DVD")],
        )
    conn.commit()

    _note(conn, show, SD, "Example.Show.S01E02.HDTV.x264-GRP", now=NOW + timedelta(hours=1))

    assert len(turned_down.kept_out(conn, NOW + timedelta(hours=1))["items"]) == 301


def test_one_look_keeps_only_so_many(conn, show, monkeypatch):
    monkeypatch.setattr(turned_down, "AT_MOST_A_LOOK", 1)

    _note(conn, show, SD, "Example.Show.S01E02.HDTV.x264-GRP")

    assert [e for _, e, _, _ in _listed(conn)] == [1]


def test_a_failure_to_keep_is_logged_and_never_raised(conn, show, caplog):
    conn.execute("DROP TABLE turned_down")

    with caplog.at_level(logging.WARNING):
        _note(conn, show, SD)

    assert "were not kept: OperationalError" in caplog.text


def test_a_title_no_longer_tracked_is_not_listed(conn, show):
    _note(conn, show, SD)

    conn.execute("DELETE FROM engine_series")
    conn.commit()

    assert turned_down.recent(conn, NOW) == []


def test_a_feed_post_the_rules_refuse_is_kept_and_the_rest_still_grabbed(conn, monkeypatch):
    world = test_rss.World(conn, monkeypatch)
    feed = test_rss._Indexer(test_rss._item(SD, 0), test_rss._item(test_rss.E02, 0))

    assert world.loop(world.indexers(feed)).poll() == 1
    assert [i["release"] for i in turned_down.recent(conn, test_rss.NOW)] == [SD]


def test_what_a_search_finds_and_the_rules_refuse_is_kept(conn, monkeypatch):
    world = test_runner.World(conn, monkeypatch)
    runner = world.runner(world.slots(test_runner._Indexer(SD)), test_runner._Grabber())
    try:
        world.queue()

        assert runner.run_next() == "none_taken"
    finally:
        runner.stop()

    assert [i["release"] for i in turned_down.recent(conn, test_runner.NOW)] == [SD]
