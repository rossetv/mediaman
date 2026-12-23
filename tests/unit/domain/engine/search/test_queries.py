"""What a search asks the indexers: ids first, a season query for packs, names for anime."""

from __future__ import annotations

from dataclasses import replace
from datetime import date

import pytest

from mediaman.domain.engine.decide.types import Episode, TitleContext, Unit
from mediaman.domain.engine.indexers.newznab import SearchKind
from mediaman.domain.engine.release import quality as q
from mediaman.domain.engine.release.profile import QualityProfile
from mediaman.domain.engine.release.upgrade import Standing
from mediaman.domain.engine.search.queries import (
    episode_queries,
    is_for,
    movie_query,
    name_queries,
    other_name_queries,
    searched_episodes,
    season_queries,
    single_queries,
    yearless_movie_query,
)

PROFILE = QualityProfile(
    kind="tv", min_quality=q.HDTV_720P, max_quality=q.BLURAY_1080P, cutoff=q.WEBDL_1080P
)


def _show(*episodes: Episode, series_type: str = "standard") -> TitleContext:
    return TitleContext(
        unit=Unit("tv", 7, 1),
        names=("Example Show",),
        profile=PROFILE,
        merged=PROFILE,
        tvdb_id=4242,
        tmdb_id=99,
        series_type=series_type,  # type: ignore[arg-type]
        episodes=episodes,
        wanted=frozenset(e.id for e in episodes),
    )


def _shape(requests):
    return [
        (r.kind, bool(r.ids), r.season, r.episode, r.query if not r.ids else None) for r in requests
    ]


def test_a_movie_is_searched_by_its_ids_with_its_name_and_year_as_the_fallback():
    ctx = TitleContext(
        unit=Unit("movie", 3),
        names=("Example Film",),
        profile=PROFILE,
        merged=PROFILE,
        year=2019,
        tmdb_id=501,
        imdb_id="tt0000501",
    )

    request = movie_query(ctx)

    assert request.kind is SearchKind.MOVIE
    assert request.ids == {"imdbid": "tt0000501", "tmdbid": 501}
    assert request.query == "Example Film 2019"


def test_two_wanted_episodes_get_a_season_query_first_then_one_query_each():
    ctx = _show(Episode(1, 1, 1), Episode(2, 1, 2))

    assert _shape(episode_queries(ctx, ctx.episodes)) == [
        (SearchKind.TV, True, 1, None, None),
        (SearchKind.TV, True, 1, 1, None),
        (SearchKind.TV, True, 1, 2, None),
    ]


def test_one_wanted_episode_gets_its_own_query_only():
    ctx = _show(Episode(1, 1, 1), Episode(2, 1, 2))

    assert _shape(episode_queries(ctx, ctx.episodes[1:])) == [(SearchKind.TV, True, 1, 2, None)]


def test_episodes_are_asked_for_by_their_scene_numbers():
    ctx = _show(Episode(1, 2, 1, scene_season=1, scene_number=11))

    [request] = episode_queries(ctx, ctx.episodes)

    assert (request.season, request.episode) == (1, 11)


def test_an_anime_is_also_searched_by_name_and_absolute_number_without_ids():
    ctx = _show(Episode(1, 1, 1, absolute=13), Episode(2, 1, 2, absolute=14), series_type="anime")

    anime = [r for r in episode_queries(ctx, ctx.episodes) if r.kind is SearchKind.ANIME]

    assert [(r.ids, r.query) for r in anime] == [
        (None, "Example Show"),
        (None, "Example Show 13"),
        (None, "Example Show 14"),
    ]


def test_a_season_browse_asks_one_query_per_season():
    ctx = _show(Episode(1, 1, 1), Episode(2, 1, 2), Episode(3, 2, 1))

    assert _shape(season_queries(ctx, ctx.episodes)) == [
        (SearchKind.TV, True, 1, None, None),
        (SearchKind.TV, True, 2, None, None),
    ]


def test_only_aired_wanted_episodes_without_a_good_file_or_a_download_are_searched():
    episodes = (
        Episode(1, 1, 1),  # missing
        Episode(2, 1, 2),  # airs within the day: a pack may hold it, a search does not ask
        Episode(3, 1, 3),  # evicted
        Episode(4, 1, 4),  # downloading
        Episode(5, 1, 5),  # file at the cutoff
        Episode(6, 1, 6),  # file below the cutoff
        Episode(7, 2, 1),  # another season
        Episode(8, 1, 7),  # not wanted
    )
    ctx = replace(
        _show(*episodes),
        wanted=frozenset(range(1, 8)),
        evicted=frozenset({3}),
        active=frozenset({4}),
        standings={5: Standing(q.WEBDL_1080P), 6: Standing(q.HDTV_720P)},
    )

    aired = {1, 3, 4, 5, 6, 7, 8}

    assert [e.id for e in searched_episodes(ctx, aired)] == [1, 6]


def test_a_season_of_many_wanted_episodes_is_asked_for_by_the_season_alone():
    ctx = _show(*(Episode(n, 1, n) for n in range(1, 6)))

    assert _shape(episode_queries(ctx, ctx.episodes)) == [(SearchKind.TV, True, 1, None, None)]


def test_a_long_anime_season_keeps_every_absolute_number_query_ahead_of_episode_queries():
    ctx = _show(*(Episode(n, 1, n, absolute=n) for n in range(1, 21)), series_type="anime")

    requests = episode_queries(ctx, ctx.episodes)

    assert _shape(requests[:2]) == [
        (SearchKind.TV, True, 1, None, None),
        (SearchKind.ANIME, False, None, None, "Example Show"),
    ]
    assert [r.query for r in requests[2:]] == [f"Example Show {n:02d}" for n in range(1, 21)]


def _dated(*days: tuple[int, date]) -> TitleContext:
    """A show posted by date, with an episode of season 9 by its number for each of *days*."""
    return _show(*(Episode(n, 9, n, asked_days=(day,)) for n, day in days))


def test_an_episode_of_a_show_posted_by_date_is_also_asked_for_by_its_day():
    ctx = _dated((1, date(2026, 12, 1)))

    assert _shape(episode_queries(ctx, ctx.episodes)) == [
        (SearchKind.TV, True, 9, 1, None),
        (SearchKind.TV, True, 2026, "12/01", None),
    ]


def test_many_dated_episodes_cost_one_query_more_for_each_year_they_aired_in():
    ctx = _dated(
        *((n, date(2025, 12, 20 + n)) for n in range(1, 6)),
        *((n, date(2026, 1, n)) for n in range(6, 11)),
    )

    by_year = [(SearchKind.TV, True, season, None, None) for season in (9, 2025, 2026)]
    assert _shape(episode_queries(ctx, ctx.episodes)) == by_year
    assert _shape(season_queries(ctx, ctx.episodes)) == by_year


def test_what_a_year_of_dated_posts_left_unread_is_asked_for_by_the_day():
    ctx = _dated(*((n, date(2026, 12, n)) for n in range(1, 7)))
    [season, year] = season_queries(ctx, ctx.episodes)

    assert is_for(year, ctx.episodes) and not is_for(year, [Episode(9, 9, 9)])
    days = [r.episode for r in single_queries(ctx, ctx.episodes, 1, {year.season})]
    assert days == ["12/05", "12/06", "12/01", "12/02"]
    numbers = [r.episode for r in single_queries(ctx, ctx.episodes, 0, {season.season})]
    assert numbers == [1, 2, 3, 4]


def test_a_dated_show_is_asked_for_by_name_and_day_where_its_posts_carry_no_id():
    ctx = _dated((1, date(2026, 12, 1)))

    assert _shape(name_queries(ctx, ctx.episodes)) == [
        (SearchKind.TV, False, 9, 1, "Example Show"),
        (SearchKind.TV, False, 2026, "12/01", "Example Show"),
    ]


def test_an_episode_whose_night_is_unsure_is_asked_for_by_both_days():
    ctx = _show(Episode(1, 9, 1, asked_days=(date(2026, 12, 31), date(2027, 1, 1))))

    assert [(r.season, r.episode) for r in episode_queries(ctx, ctx.episodes)] == [
        (9, 1),
        (2026, "12/31"),
        (2027, "01/01"),
    ]


@pytest.mark.parametrize(
    ("released", "namesakes", "without"),
    [
        ({2019, 2020}, set(), "Example Film"),
        ({2019}, set(), None),
        ({2019, 2020}, {2020}, None),
    ],
)
def test_only_a_film_that_may_be_posted_a_year_off_has_a_query_without_its_year(
    released, namesakes, without
):
    ctx = TitleContext(
        unit=Unit("movie", 3),
        names=("Example Film",),
        profile=PROFILE,
        merged=PROFILE,
        year=2019,
        release_years=frozenset(released),
        namesake_years=frozenset(namesakes),
    )
    again = yearless_movie_query(ctx)
    assert (again and again.query) == without
    assert movie_query(ctx).query == "Example Film 2019"


@pytest.mark.parametrize(
    ("known_as", "asked"),
    [
        (("Former Show", "Another Show Name"), ["Former Show"]),
        # What these find, the show's own name finds.
        (("Example Show (2019)", "EXAMPLE: Show!", "Former Show"), ["Former Show"]),
        # Posts are named in Latin letters.
        (("例の番組", "Fórmer Show"), ["Former Show"]),
        (("Example Show US", "例の番組"), []),
    ],
)
def test_a_show_is_asked_for_by_the_first_other_name_that_could_find_more(known_as, asked):
    ctx = replace(_show(Episode(1, 1, 1), Episode(2, 1, 2)), known_as=known_as)

    found = other_name_queries(ctx, ctx.episodes)

    assert _shape(found) == [(SearchKind.TV, False, 1, None, name) for name in asked]


def test_one_anime_episode_is_asked_for_by_the_other_name_and_its_absolute_number():
    ctx = replace(
        _show(Episode(1, 1, 1, absolute=13), series_type="anime"), known_as=("Former Show",)
    )

    assert [r.query for r in other_name_queries(ctx, ctx.episodes)] == [
        "Former Show",
        "Former Show 13",
    ]


@pytest.mark.parametrize(
    ("name", "sent"),
    [
        ("The Keeper's Lamp", "The Keepers Lamp"),
        ("The Keeper’s Lamp", "The Keepers Lamp"),
        ("Harbour: Nightfall", "Harbour Nightfall"),
        ("Salt & Vinegar Road", "Salt and Vinegar Road"),
        ("Q.U.I.L.L.", "Q U I L L"),
        ("12,000 Lamps", "12000 Lamps"),
        ("The 1.000.000 Lamp", "The 1000000 Lamp"),
        ("Lamps 3,14 and 5,2000", "Lamps 3 14 and 5 2000"),
        ("Crème Brûlée – Søren's Straße", "Creme Brulee Sorens Strasse"),
        ("바다의 노래", "바다의 노래"),
        ("がっこうの庭", "がっこうの庭"),
        ("Тихий дом", "Тихий дом"),
        ("!!!", "!!!"),
    ],
)
def test_a_name_is_sent_as_posts_spell_it(name, sent):
    ctx = replace(
        _show(Episode(1, 1, 1, absolute=13), series_type="anime"), names=(name,), year=2019
    )

    assert movie_query(ctx).query == f"{sent} 2019"
    assert [r.query for r in episode_queries(ctx, ctx.episodes)] == [sent, f"{sent} 13", sent]


def test_an_other_name_that_differs_only_by_punctuation_is_not_asked_for_again():
    ctx = replace(
        _show(Episode(1, 1, 1)),
        names=("Salt & Vinegar's Road",),
        known_as=("Salt and Vinegars: Road", "Vinegar Lane: Return"),
    )

    assert [r.query for r in other_name_queries(ctx, ctx.episodes)] == ["Vinegar Lane Return"]


def test_an_other_name_with_letters_posts_spell_in_ascii_is_asked_for():
    ctx = replace(_show(Episode(1, 1, 1)), known_as=("Тихий дом", "Łódź Straße Ærø þing œuf đað"))

    assert [r.query for r in other_name_queries(ctx, ctx.episodes)] == [
        "Lodz Strasse AEro thing oeuf dad"
    ]


@pytest.mark.parametrize(
    ("language", "name", "sent", "also"),
    [
        ("de", "Über die Brücke nach Köln", "Ueber die Bruecke nach Koeln",
         ["Uber die Brucke nach Koln"]),
        ("de", "Die Mädchenstraße", "Die Maedchenstrasse", ["Die Madchenstrasse"]),
        ("de", "Die Straße", "Die Strasse", []),
        ("sv", "Över bron", "Over bron", []),
        (None, "M*A*S*H", "MASH", ["M A S H"]),
        (None, "The K.C. Files", "The K C Files", []),
    ],
)  # fmt: skip
def test_a_name_is_sent_as_posts_in_its_language_write_it(language, name, sent, also):
    ctx = replace(
        _show(Episode(1, 1, 1)), names=(name,), original_language=language, known_as=(name,)
    )

    assert [r.query for r in name_queries(ctx, ctx.episodes)] == [sent]
    assert [r.query for r in other_name_queries(ctx, ctx.episodes)] == also


@pytest.mark.parametrize(
    ("name", "other", "asked"),
    [
        ("Gull Bridge", "Die Möwenbrücke", ["Die Moewenbruecke", "Die Mowenbrucke"]),
        ("Die Möwenbrücke", "Gull Bridge", ["Gull Bridge", "Die Mowenbrucke"]),
        # Still one more, the plain spelling of the title's own name.
        ("Die Möwenbrücke", "Über Möwen", ["Ueber Moewen", "Die Mowenbrucke"]),
    ],
)
def test_beside_another_name_one_plain_spelling_is_asked_for(name, other, asked):
    ctx = replace(_show(Episode(1, 1, 1)), names=(name,), original_language="de", known_as=(other,))

    assert [r.query for r in other_name_queries(ctx, ctx.episodes)] == asked


def test_an_anime_episodes_plain_spelling_is_one_more_query_and_no_more():
    ctx = replace(
        _show(Episode(1, 1, 1, absolute=13), series_type="anime"),
        names=("Die Möwenbrücke",),
        original_language="de",
        known_as=("Gull Bridge",),
    )

    assert [r.query for r in other_name_queries(ctx, ctx.episodes)] == [
        "Gull Bridge",
        "Gull Bridge 13",
        "Die Mowenbrucke",
    ]


def test_a_dotted_names_joined_spelling_is_not_asked_for_as_another_name():
    ctx = replace(_show(Episode(1, 1, 1)), names=("Q.U.I.L.L.",), known_as=("QUILL",))

    assert other_name_queries(ctx, ctx.episodes) == []
