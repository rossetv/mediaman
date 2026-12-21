"""Reading an indexer's item as a release: its time for the blocklist and the episodes it holds."""

from __future__ import annotations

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
        attrs={},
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
