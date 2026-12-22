"""Reading an indexer's item as a release: its time for the blocklist and the episodes it holds."""

from __future__ import annotations

from dataclasses import replace
from unittest.mock import MagicMock

import pytest

from mediaman.domain.engine import state
from mediaman.domain.engine.decide.candidate import build_candidate
from mediaman.domain.engine.decide.types import Episode, TitleContext, Unit
from mediaman.domain.engine.indexers.newznab import NewznabClient, NewznabConfig, NewznabItem
from mediaman.domain.engine.release import quality as q
from mediaman.domain.engine.release.profile import QualityProfile

NAME = "Example.Show.S01E02.1080p.WEB-DL-GRP"
PROFILE = QualityProfile(
    kind="tv", min_quality=q.HDTV_720P, max_quality=q.BLURAY_1080P, cutoff=q.WEBDL_1080P
)

_FEED = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:newznab="http://www.newznab.com/DTD/2010/feeds/attributes/">
  <channel>
    <item>
      <title>{NAME}</title>
      <guid isPermaLink="false">repost-guid</guid>
      <link>https://indexer.example.invalid/get/repost-guid</link>
      <pubDate>Tue, 15 Dec 2026 09:30:00 +0100</pubDate>
      <newznab:attr name="size" value="2000000000"/>
      <newznab:attr name="category" value="5040"/>
    </item>
  </channel>
</rss>"""


def _ctx(episodes: tuple[Episode, ...] = (), series_type: str = "standard") -> TitleContext:
    return TitleContext(
        unit=Unit("tv", 1, 1),
        names=("Example Show",),
        profile=PROFILE,
        merged=PROFILE,
        episodes=episodes,
        series_type=series_type,  # type: ignore[arg-type]
    )


def _feed_item() -> NewznabItem:
    http = MagicMock()
    http.get.return_value.content = _FEED.encode()
    config = NewznabConfig(
        base_url="https://indexer.example.invalid", api_key="key", name="Example", id=3
    )
    (item,) = NewznabClient(config, http=http).rss()
    return item


def _item(title: str) -> NewznabItem:
    return NewznabItem(
        title=title,
        guid="g",
        link="https://indexer.example.invalid/get/g",
        size=None,
        pubdate=None,
        indexer_id=3,
        categories=(),
        grabs=None,
        tvdbid=None,
        imdbid=None,
        tmdbid=None,
        tvmazeid=None,
    )


def test_a_feed_time_with_an_offset_is_kept_in_utc() -> None:
    assert build_candidate(_feed_item(), _ctx()).published_at == "2026-12-15T08:30:00+00:00"


def test_a_blocklisted_release_reposted_under_a_new_guid_is_still_matched(conn) -> None:
    conn.execute(
        "INSERT INTO engine_indexers (id, name, base_url, api_key, added_at)"
        " VALUES (3, 'Example', 'https://indexer.example.invalid', 'k', '2026-12-01T00:00:00Z')"
    )
    conn.commit()
    state.add_blocklist(
        conn,
        "tv",
        1,
        NAME,
        "2026-12-16T00:00:00+00:00",
        guid="first-guid",
        indexer_id=3,
        published_at="2026-12-15T08:31:00+00:00",
    )
    candidate = build_candidate(_feed_item(), _ctx())
    assert state.is_blocklisted(
        conn,
        "tv",
        candidate.name,
        guid=candidate.guid,
        indexer_id=candidate.indexer_id,
        published_at=candidate.published_at,
    )


# Season 1 runs to episode 13 in the title's own numbering; the scene starts season 2 there.
_SPLIT = (
    Episode(12, 1, 12),
    Episode(13, 1, 13, scene_season=2, scene_number=1),
    Episode(21, 2, 1, scene_season=2, scene_number=2),
    Episode(22, 2, 2, scene_season=2, scene_number=3),
)


@pytest.mark.parametrize(
    ("name", "ids"),
    [
        ("Example.Show.S02E01.1080p.WEB-DL-GRP", (13,)),
        ("Example.Show.S02E02.1080p.WEB-DL-GRP", (21,)),
        ("Example.Show.S01E12.1080p.WEB-DL-GRP", (12,)),
        ("Example.Show.S02.1080p.WEB-DL-GRP", (13, 21, 22)),
        ("Example.Show.S01.1080p.WEB-DL-GRP", (12,)),
        ("Example.Show.S01E40.1080p.WEB-DL-GRP", ()),
    ],
)
def test_scene_numbers_are_read_before_the_titles_own(name, ids) -> None:
    assert build_candidate(_item(name), _ctx(_SPLIT)).episode_ids == ids


def test_an_anime_release_is_read_by_its_absolute_number_scene_first() -> None:
    episodes = (
        Episode(1, 1, 5, absolute=17),
        Episode(2, 1, 6, absolute=18, scene_absolute=17),
    )
    candidate = build_candidate(_item("[Grp] Example Show - 17 [1080p]"), _ctx(episodes, "anime"))
    assert candidate.episode_ids == (2,)


# Two seasons of twelve, numbered through as anime releases number them.
_TWO_SEASONS = tuple(
    Episode(100 * season + n, season, n, absolute=12 * (season - 1) + n)
    for season in (1, 2)
    for n in range(1, 13)
)


@pytest.mark.parametrize(
    ("name", "ids"),
    [
        ("[Grp] Example Show - 05 [1080p]", (105,)),
        ("[Grp] Example Show 2nd Season - 05 [1080p]", (205,)),
        ("[Grp] Example Show (2nd Season) - 05 [1080p]", (205,)),
        ("[Grp] Example Show Second Season - 05 [1080p]", (205,)),
        ("[Grp] Example Show 2nd Season - 17 [1080p]", (205,)),
        ("[Grp] Example Show 2nd Season 05 [1080p]", (205,)),
        ("[Grp] Example Show S2 05 [1080p]", (205,)),
        ("Example Show 2nd Season - 05 [1080p]", (205,)),
        ("[Grp] Example Show 2nd Season (01-12) [1080p]", tuple(range(201, 213))),
        ("[Grp] Example Show 3rd Season - 05 [1080p]", ()),
        ("[Grp] Example Show 2nd Season Part 2 - 05 [1080p]", ()),
        ("[Grp] Example Show Final Season - 05 [1080p]", ()),
        ("[Grp] Example Show II - 05 [1080p]", (205,)),
        ("[Grp] Example Show II - Subtitle Arc - 05 [1080p]", (205,)),
        ("[Grp] Example Show III Subtitle Arc - 05 [1080p]", ()),
        ("[Grp] Example Show IV - Subtitle Arc - 14 [1080p]", ()),
        ("[Grp] Example Show Part II - 05 [1080p]", ()),
        # A number counted through the show is read only where it lands in the season said.
        ("[Grp] Example Show II - 14 [1080p]", (202,)),
        ("[Grp] Example Show 2nd Season Part 2 - 17 [1080p]", (205,)),
        ("[Grp] Example Show II - 12 [1080p]", (212,)),
        ("[Grp] Example Show III - 13 [1080p]", ()),
        ("[Grp] Example Show IV - 14 [1080p]", ()),
        # A final season's number that could yet count within it is unclear.
        ("[Grp] Example Show Final Season - 13 [1080p]", ()),
        ("[Grp] Example Show (The Final Season) - 17 [1080p]", ()),
    ],
)
def test_an_anime_name_that_says_a_season_is_never_read_as_another(name, ids) -> None:
    assert build_candidate(_item(name), _ctx(_TWO_SEASONS, "anime")).episode_ids == ids


def _numbered_through(*sizes: int) -> tuple[Episode, ...]:
    places = [(season, n) for season, size in enumerate(sizes, 1) for n in range(1, size + 1)]
    return tuple(Episode(100 * s + n, s, n, absolute=i) for i, (s, n) in enumerate(places, 1))


@pytest.mark.parametrize(
    ("name", "ids"),
    [
        ("[Grp] Example Show II - 14 [1080p]", (214,)),
        ("[Grp] Example Show II (13-24) [1080p]", tuple(range(213, 225))),
        ("[Grp] Example Show II - 30 [1080p]", (218,)),
        # A part may count its own episodes, so a number the season also has is unclear.
        ("[Grp] Example Show 2nd Season Part 2 - 14 [1080p]", ()),
    ],
)
def test_a_number_the_said_season_has_counts_within_it(name, ids) -> None:
    ctx = _ctx(_numbered_through(12, 24), "anime")
    assert build_candidate(_item(name), ctx).episode_ids == ids


_SECOND = tuple(range(201, 213))
_ONE_SEASON_ANIME = tuple(Episode(100 + n, 1, n, absolute=n) for n in range(1, 13))


@pytest.mark.parametrize(
    ("name", "ids"),
    [
        # A number the season also has is unclear beside a part, and never the first season's.
        ("[Grp] Example Show S2 Part 2 - 05 [1080p]", ()),
        ("Example Show S2 Part 2 - 05 [1080p]", ()),
        ("Example Show S02 Cour 2 - 05 [1080p]", ()),
        ("[Grp] Example Show Season 2 Part 2 - 05 [1080p]", ()),
        ("[Grp] Example Show S2 Part 2 - 17 [1080p]", (205,)),
        ("Example Show S2 Part 2 - 17 [1080p]", (205,)),
        # So is one beside an arc, which may start its numbers again.
        ("[Grp] Example Show S2 - Subtitle Arc - 05 [1080p]", ()),
        ("Example Show S02 Subtitle Arc - 05 [1080p]", ()),
        ("[Grp] Example Show S2 - Subtitle Arc 05 [1080p]", ()),
        ("[Grp] Example Show S2 - Subtitle Arc - 05 1080p WEB", ()),
        ("[Grp] Example Show 2nd Season Subtitle Arc - 05 [1080p]", ()),
        ("[Grp] Example Show S2 - Subtitle Arc - 17 [1080p]", (205,)),
        ("Example Show S3 Subtitle Arc - 05 [1080p]", ()),
        # No number of an episode follows these: the season's pack still.
        ("[Grp] Example Show S2 - Subtitle Arc [1080p]", _SECOND),
        ("[Grp] Example Show S2 Subtitle Arc (01-12) [1080p]", _SECOND),
        ("Example.Show.S2.Subtitle.Arc.1080p.WEB-GRP", _SECOND),
        ("[Grp] Example Show S2 (01-12) [1080p]", _SECOND),
        ("[Grp] Example Show S2 [BD 1080p FLAC 2.0]", _SECOND),
        ("[Grp] Example Show S2 1080p WEB H.264", _SECOND),
        ("Example.Show.S2.1080p.WEB.H.264-ARC", _SECOND),
        ("[Grp] Example Show S2 Vol. 02 [BD]", _SECOND),
    ],
)
def test_a_short_season_before_more_words_is_that_season(name, ids) -> None:
    assert build_candidate(_item(name), _ctx(_TWO_SEASONS, "anime")).episode_ids == ids


@pytest.mark.parametrize(
    "words",
    [
        *("OVA", "The Movie", "OAD", "SP", "PV", "Recap", "Mini Anime", "Specials"),
        *("NCOP", "NCED", "Trailer", "Preview"),
        # Nor any word that is not known to leave the number the season's.
        "Petit",
    ],
)
@pytest.mark.parametrize("name", ["[Grp] Example Show S2 {} - 01", "Example Show II {} - 01"])
def test_a_number_after_words_that_name_no_episode_is_no_episode(words, name) -> None:
    ctx = _ctx(_TWO_SEASONS, "anime")
    assert build_candidate(_item(f"{name.format(words)} [1080p]"), ctx).episode_ids == ()


@pytest.mark.parametrize("part", ["Pt. 2", "Pt 2", "P2", "Second Half", "2nd Half", "2nd Cour"])
@pytest.mark.parametrize("name", ["[Grp] Example Show S2 {}", "Example Show S2 {}"])
def test_every_way_of_saying_a_part_is_one(part, name) -> None:
    ctx = _ctx(_TWO_SEASONS, "anime")
    name = name.format(part)
    assert build_candidate(_item(f"{name} - 05 [1080p]"), ctx).episode_ids == ()
    assert build_candidate(_item(f"{name} - 17 [1080p]"), ctx).episode_ids == (205,)


@pytest.mark.parametrize(
    ("name", "ids"),
    [
        ("[Grp] Example Show S2P2 - 05 [1080p]", ()),
        ("Example Show S2P2 - 17 [1080p]", (205,)),
        ("[Grp] Example Show S02E05 - The Movie Special [1080p]", (205,)),
    ],
)
def test_a_part_written_onto_the_season_and_an_episode_named_in_full_are_read(name, ids) -> None:
    assert build_candidate(_item(name), _ctx(_TWO_SEASONS, "anime")).episode_ids == ids


@pytest.mark.parametrize(
    ("episodes", "name"),
    [
        (_ONE_SEASON_ANIME, "[Grp] Kaze Stories II - 05 [1080p]"),
        (_ONE_SEASON_ANIME, "[Grp] Kaze Stories II (01-12) [1080p]"),
        (_TWO_SEASONS, "[Grp] Kaze Stories III - 17 [1080p]"),
    ],
)
@pytest.mark.parametrize("known_as", ["name", "alias"])
def test_a_numeral_after_a_name_of_the_show_is_a_season_whatever_its_aliases_say(
    episodes, name, known_as
) -> None:
    sequels = ("Kaze Stories II", "Kaze Stories III")
    ctx = replace(_ctx(episodes, "anime"), names=("Kaze Stories",), aliases=sequels)
    if known_as == "alias":
        ctx = replace(ctx, names=("Wind Tales",), aliases=("Kaze Stories", *sequels))
    assert build_candidate(_item(name), ctx).episode_ids == ()


@pytest.mark.parametrize(
    "name",
    [
        "Example.Show.S02.Subtitle.Arc.1080p.WEB-DL-GRP",
        "[Grp] Example Show S2 - Subtitle Arc [1080p]",
        "[Grp] Example Show (Season 2 Subtitle Arc) [1080p]",
    ],
)
def test_a_seasons_pack_named_for_its_arc_is_the_whole_season(name) -> None:
    ctx = _ctx(_numbered_through(12, 13), "anime")
    assert build_candidate(_item(name), ctx).episode_ids == tuple(range(201, 214))


def test_a_numeral_an_alias_holds_is_no_season_the_show_lacks() -> None:
    ctx = replace(_ctx(_ONE_SEASON_ANIME, "anime"), aliases=("Kaze Stories II",))
    candidate = build_candidate(_item("[Grp] Kaze Stories II - 05 [1080p]"), ctx)
    assert candidate.episode_ids == (105,)


@pytest.mark.parametrize(
    ("title", "name"),
    [
        ("Example Show II", "[Grp] Example Show II - Subtitle Arc - 05 [1080p]"),
        ("Example Show V", "[Grp] Example Show V - 05 [1080p]"),
        ("Example Show S2", "Example Show S2 Subtitle Arc - 05 [1080p]"),
    ],
)
def test_a_numeral_of_the_shows_own_name_is_no_season_before_a_subtitle(title, name) -> None:
    ctx = replace(_ctx(_TWO_SEASONS, "anime"), names=(title,))
    assert build_candidate(_item(name), ctx).episode_ids == (105,)


@pytest.mark.parametrize(
    ("sizes", "name", "ids"),
    [
        # Taken where the number is past anything the last season could still hold.
        ((12, 12, 12), "[Grp] Example Show Final Season - 26 [1080p]", (302,)),
        ((12, 12, 12), "[Grp] Example Show (The Final Season) - 36 [1080p]", (312,)),
        ((12, 12, 12), "[Grp] Example Show Final Season - 25 [1080p]", ()),
        ((40, 12), "[Grp] Example Show Final Season - 30 [1080p]", ()),
    ],
)
def test_a_final_season_takes_only_a_number_counted_through_the_show(sizes, name, ids) -> None:
    ctx = _ctx(_numbered_through(*sizes), "anime")
    assert build_candidate(_item(name), ctx).episode_ids == ids


def test_a_numeral_that_is_part_of_the_shows_own_name_is_no_season() -> None:
    ctx = replace(_ctx(_TWO_SEASONS, "anime"), names=("Example Show II",))
    candidate = build_candidate(_item("[Grp] Example Show II - 05 [1080p]"), ctx)
    assert candidate.episode_ids == (105,)


_ONE_SEASON = tuple(Episode(100 + n, 1, n, absolute=n) for n in range(1, 13))


@pytest.mark.parametrize(
    ("title", "name", "ids"),
    [
        ("Example 2nd Season", "[Grp] Example 2nd Season - 05 [1080p]", (105,)),
        ("Our Second Season", "[Grp] Our Second Season - 05 [1080p]", (105,)),
        ("Our Second Season", "Our Second Season - 05 [1080p]", (105,)),
        ("Example 2nd Season", "[Grp] Example 2nd Season S2 - 05 [1080p]", ()),
        ("Example", "[Grp] Example 2nd Season - 05 [1080p]", ()),
    ],
)
def test_a_season_said_by_the_shows_own_title_is_no_season(title, name, ids) -> None:
    ctx = replace(_ctx(_ONE_SEASON, "anime"), names=(title,))
    assert build_candidate(_item(name), ctx).episode_ids == ids


_MINISERIES = (Episode(1, 0, 1), *(Episode(100 + n, 1, n) for n in range(1, 11)))


@pytest.mark.parametrize(
    ("name", "episodes", "ids"),
    [
        ("Example.Show.5of10.1080p.WEB-DL-GRP", _MINISERIES, (105,)),
        ("Example Show (5 of 10) 1080p WEB-DL-GRP", _MINISERIES, (105,)),
        ("Example.Show.Part.5.1080p.WEB-DL-GRP", _MINISERIES, (105,)),
        ("Example.Show.5of8.1080p.WEB-DL-GRP", _MINISERIES, ()),
        ("Example.Show.Part.11.1080p.WEB-DL-GRP", _MINISERIES, ()),
        # A year after the part is how a film in parts is posted.
        ("Example.Show.Part.2.2010.1080p.BluRay.x264-GRP", _MINISERIES, ()),
        # Portuguese audio.
        ("Example.Show.PT.5.1.1080p.WEB-DL-GRP", _MINISERIES, ()),
        ("Example.Show.Part.2.1080p.WEB-DL-GRP", _TWO_SEASONS, ()),
        ("Example.Show.Part.3.The.Harbour.1080p.WEB-DL-GRP", _MINISERIES, (103,)),
        ("Example.Show.Pt.3.Making.Of.1080p.WEB-DL-GRP", _MINISERIES, ()),
        ("Example.Show.Part.3.of.10.Extras.1080p.WEB-DL-GRP", _MINISERIES, ()),
        ("Example.Show.3of10.The.Making.Of.1080p.WEB-DL-GRP", _MINISERIES, ()),
        ("Example.Show.Part.3.Behind.the.Scenes.1080p.WEB-DL-GRP", _MINISERIES, ()),
        ("Example.Show.Part.3.Plus.Extras.1080p.WEB-DL-GRP", _MINISERIES, (103,)),
    ],
)
def test_a_miniseries_part_is_read_only_where_one_season_holds_it(name, episodes, ids) -> None:
    assert build_candidate(_item(name), _ctx(episodes)).episode_ids == ids


@pytest.mark.parametrize(
    "name",
    [
        "Example.Show.Chapter.3.Part.2.1080p.WEB-DL-GRP",
        "Example.Show.2026.12.01.Part.2.1080p.WEB-DL-GRP",
    ],
)
def test_an_id_does_not_make_a_storys_part_an_episode(name) -> None:
    ctx = replace(_ctx(_MINISERIES), tvdb_id=5001)
    candidate = build_candidate(replace(_item(name), tvdbid=5001), ctx)
    assert candidate.episode_ids == ()
