"""Which of two shows of one name a release name or a video's length is of. An older animated show,
its episodes 23 minutes long, and a newer one with people, 50 to 60: nothing that proves the other
show's is taken for this one's, and nothing right is refused for a year, a number in a title or
what is not known."""

from __future__ import annotations

from dataclasses import replace

import pytest

from mediaman.domain.engine.decide.whose import (
    Says,
    Show,
    Told,
    length_would_tell,
    name_of,
    places_titled,
    runs_as,
    whose_name,
)
from mediaman.domain.engine.release.parse_tv import parse_series

OLD = Show(
    "Harbour Lights", 2005, 23,
    {
        (0, 1): Told("The Making of Harbour Lights", "2007-09-11"),
        (1, 1): Told("The Boy on the Pier", "2005-02-21", 23),
        (1, 4): Told("The Keepers of the Rock", "2005-03-04", 23),
        (1, 8): Told("Storm Warning (2)", "2005-04-15", 23),
        (1, 9): Told("The Lost Chart", "2005-04-29", 24),
        (2, 1): Told("The Lamp State", "2006-03-17", 24),
        (2, 3): Told("Return to the Rock", "2006-04-07", 24),
        (2, 14): Told("City of Fog", "2006-09-22", 24),
    },
)  # fmt: skip
NEW = Show(
    "Harbour Lights (2024)", 2024, 55,
    {
        (1, 1): Told("Finn", "2024-02-22", 60),
        (1, 4): Told("Into the Dark", "2024-02-22", 56),
        (1, 8): Told("Legends", "2024-02-22", 58),
        (2, 1): Told("Somewhere Safe", "2026-06-25", 60),
        (2, 3): Told("City of Fog", "2026-06-25", 61),
    },
)  # fmt: skip


def _whose(name: str, ours: Show = OLD, *others: Show, places=None, posted=None):
    parsed = parse_series(name)
    held = places or [(s, n) for s in parsed.seasons for n in parsed.episodes]
    return whose_name(parsed, ours, held, others, posted=posted)


@pytest.mark.parametrize(
    "name",
    [
        "Harbour.Lights.S01E01.2024.2160p.NF.WEB-DL.DDP5.1.H.265-GRP",
        "Harbour.Lights.S01E08.FRENCH.2024.1080p.WEBRip-GRP",
        "Harbour.Lights.S01.2024.2160p.NF.WEB-DL.H.265-GRP",
        "Harbour.Lights.2024.S01E01.1080p.WEB.h264-GRP",
        "Harbour.Lights.S02E01.Somewhere.Safe.2160p.NF.WEB-DL.H.265-GRP",
        "Harbour.Lights.S01E04.REPACK.Into.the.Dark.1080p.WEBRip-GRP",
        "Harbour.Lights.S01E04.Dans.le.Noir.2024.1080p.WEBRip-GRP",
    ],
)
def test_a_name_that_proves_the_other_show_is_the_others(name):
    said = _whose(name, OLD, NEW)
    assert (said.says, said.other) == (Says.OTHER, NEW)
    assert _whose(name, NEW, OLD).says is Says.OURS


def test_a_title_this_show_gives_another_episode_leaves_the_name_open_but_leans_to_the_other():
    said = _whose("Harbour.Lights.S02E03.City.of.Fog.2160p.NF.WEB-DL.H.265-GRP", OLD, NEW)
    assert (said.says, said.other, said.among) == (Says.NOTHING, NEW, (NEW,))


def test_a_name_left_open_names_every_show_it_may_be_of():
    third = replace(NEW, title="Harbour Lights (2015)", year=2015)
    said = _whose("Harbour.Lights.S01E01.2160p.WEB-DL.H.265-GRP", OLD, NEW, third)
    assert said.among == (NEW, third)


@pytest.mark.parametrize(
    "name",
    [
        "Harbour.Lights.S01E01.The.Boy.on.the.Pier.1080p.BluRay.x264-GRP",
        "Harbour.Lights.2005.S01E01.1080p.WEB-DL.H.264-GRP",
        "Harbour.Lights.S01E08.Storm.Warning.Part.2.1080p.WEB-DL-GRP",
        # The other show has no such episode.
        "Harbour.Lights.S01E09.1080p.BluRay.x264-GRP",
        # This show's own title without the number of its part, or under another number.
        "Harbour.Lights.S01E08.Storm.Warning.1080p.BluRay.x264-GRP",
        "Harbour.Lights.S01E04.The.Lost.Chart.1080p.BluRay.x264-GRP",
        # The year a disc came out.
        "Harbour.Lights.S01E01.The.Boy.on.the.Pier.2018.1080p.BluRay.x264-GRP",
    ],
)
def test_a_name_that_proves_this_show_is_its_own(name):
    assert _whose(name, OLD, NEW).says is Says.OURS


@pytest.mark.parametrize(
    "name",
    [
        "Harbour.Lights.S01E08.FRENCH.VFF.1080p.NF.WEBRip.AV1-GRP",
        "Harbour.Lights.S02.2160p.NF.WEB-DL.DV.HDR.H.265-GRP",
        # A group, not the other show's title.
        "Harbour.Lights.S01E08-LEGENDS",
        # The year says one, the title the other.
        "Harbour.Lights.S01E04.Into.the.Dark.2005.1080p.WEBRip-GRP",
    ],
)
def test_a_name_that_does_not_tell_is_left_open(name):
    assert _whose(name, OLD, NEW).says is Says.NOTHING


def test_a_release_posted_before_the_other_show_aired_is_not_the_others():
    name = "Harbour.Lights.S01E08.1080p.BluRay.x264-GRP"
    assert _whose(name, OLD, NEW, posted="2016-05-01T10:00:00+00:00").says is Says.OURS
    assert _whose(name, OLD, NEW, posted="2024-03-01T10:00:00+00:00").says is Says.NOTHING


LONG = Show(
    "Some Show", 2019, 45,
    {
        (5, 1): Told("The Return", "2023-10-01"),
        (5, 2): Told("1984", "2023-10-08"),
        (5, 3): Told(None, "2023-10-15"),
        (6, 1): Told("Not Dated", None),
    },
)  # fmt: skip


@pytest.mark.parametrize(
    ("name", "says"),
    [
        ("Some.Show.S05E01.2023.1080p.WEB-DL.H.264-GRP", Says.OURS),  # the year it aired
        ("Some.Show.S05E01.2024.1080p.WEB-DL.H.264-GRP", Says.OURS),  # a year of slack
        ("Some.Show.S05.2023.1080p.WEB-DL.H.264-GRP", Says.OURS),
        ("Some.Show.S05E01.2019.1080p.WEB-DL.H.264-GRP", Says.OURS),  # the show's own
        ("Some.Show.S05E02.1984.1080p.WEB-DL.H.264-GRP", Says.OURS),  # its title
        ("Some.Show.S05E01.Summer.of.1969.1080p.WEB-DL-GRP", Says.OURS),
        ("Some.Show.S06E01.2012.1080p.WEB-DL.H.264-GRP", Says.OURS),  # when it aired is unknown
        ("Some.Show.S05E01.1998.1080p.WEB-DL.H.264-GRP", Says.WRONG_YEAR),
        ("Some.Show.S05E01.The.Return.1080p.WEB-DL.1998-GRP", Says.OURS),  # past the quality
    ],
)
def test_a_year_makes_a_name_doubtful_only_when_it_fits_neither_the_show_nor_its_dates(name, says):
    assert _whose(name, LONG).says is says


def test_a_number_the_shows_own_name_ends_on_is_no_year():
    show = replace(LONG, title="Some Show 2099")
    assert _whose("Some.Show.2099.S05E01.1080p.WEB-DL.H.264-GRP", show).says is Says.OURS


def test_a_title_many_shows_have_proves_nothing_of_another():
    pilot = replace(NEW, episodes={(1, 1): Told("Pilot", "2024-02-22")})
    name = "Harbour.Lights.S01E01.Pilot.1080p.WEB-GRP"
    assert _whose(name, OLD, pilot).says is Says.NOTHING
    # Nor of this one: the other may call it so too.
    assert _whose(name, replace(OLD, episodes=pilot.episodes), pilot).says is Says.NOTHING


def test_a_year_among_words_nobody_knows_proves_nothing_where_the_episode_has_no_title_of_its_own():
    ours = replace(OLD, episodes={(1, 4): Told("Episode 4", "2005-03-04", 23)})
    name = "Harbour.Lights.S01E04.Summer.Special.2024.1080p.WEB-DL-GRP"
    assert _whose(name, ours, NEW).says is Says.NOTHING
    assert _whose(name, OLD, NEW).says is Says.OTHER


def test_names_are_the_same_once_a_year_or_country_in_brackets_is_gone():
    assert name_of("Harbour Lights (2024)") == name_of("Harbour-Lights (UK)")
    assert name_of("Harbour Lights") != name_of("Harbour Lights Abroad")


@pytest.mark.parametrize(
    ("minutes", "places", "says"),
    [
        (23, [(1, 1)], Says.OURS),
        (60, [(1, 1)], Says.OTHER),
        (47, [(1, 1), (1, 4)], Says.OURS),  # two episodes in one file
        (33, [(1, 1)], Says.OURS),  # an extended one
        (46, [(1, 1)], Says.NOTHING),  # it may hold the next one too
        (60, [(0, 1)], Says.NOTHING),  # a special runs any length
        (150, [(1, 1)], Says.NOTHING),  # neither's
        (None, [(1, 1)], Says.NOTHING),
    ],
)
def test_a_length_is_the_others_only_when_far_from_this_shows_and_near_the_others(
    minutes, places, says
):
    seconds = None if minutes is None else minutes * 60.0
    theirs = [(1, 1)] if places == [(0, 1)] else places
    assert runs_as(seconds, OLD, places, NEW, theirs) is says


def test_a_video_of_twice_the_length_is_the_others_only_when_named_so():
    def runs(minutes, *, named):
        other = replace(NEW, episodes={(1, 1): Told("Finn", "2024-02-22", 49)})
        return runs_as(minutes * 60.0, OLD, [(1, 1)], other, named=named)

    assert runs(49, named=True) is Says.OTHER
    assert runs(46.2, named=True) is Says.OTHER
    assert runs(49, named=False) is Says.NOTHING


@pytest.mark.parametrize(
    ("ours", "other", "tells"), [(23, 55, True), (45, 60, False), (30, 22, False), (24, 48, False)]
)
def test_a_length_would_tell_only_where_the_others_video_would_be_known(ours, other, tells):
    show, newer = Show("One", 2005, ours), Show("One", 2024, other)
    assert length_would_tell(show, [(1, 1)], [newer]) is tells
    # Every show of the name has to be told apart.
    assert not length_would_tell(show, [(1, 1)], [newer, Show("One", 2015, ours)])


def test_a_length_tells_nothing_where_one_is_unknown_or_both_shows_run_alike():
    assert runs_as(3600.0, replace(OLD, minutes=None, episodes={}), [(1, 1)], NEW) is Says.NOTHING
    assert runs_as(3600.0, OLD, [(1, 1)], replace(NEW, minutes=26, episodes={})) is Says.NOTHING


def test_an_episode_title_in_plain_letters_is_known_as_one_with_nordic_letters():
    show = Show("Example Show", episodes={(1, 1): Told("Søren Łaskis Straße")})
    name = parse_series("Example.Show.S01E01.Soren.Laskis.Strasse.1080p.WEB-DL.H264-GRP")

    assert places_titled(name, show) == {(1, 1)}
