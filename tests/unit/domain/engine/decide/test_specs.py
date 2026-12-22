"""The decision rules: what a release is refused for, and which refusals a replacing grab may pass."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from mediaman.domain.engine.api import RejectionKind, Release, TitleKey
from mediaman.domain.engine.decide.candidate import build_candidate
from mediaman.domain.engine.decide.specs import evaluate
from mediaman.domain.engine.decide.types import Episode, Reason, TitleContext, Unit, Verdict
from mediaman.domain.engine.indexers.newznab import NewznabItem
from mediaman.domain.engine.release import quality as q
from mediaman.domain.engine.release.profile import QualityProfile
from mediaman.domain.engine.release.upgrade import Standing

MB = 1024 * 1024
GB = 1024 * MB
POSTED = datetime(2026, 12, 14, 10, 0, tzinfo=UTC)

TV_PROFILE = QualityProfile(
    kind="tv", min_quality=q.HDTV_720P, max_quality=q.BLURAY_1080P, cutoff=q.WEBDL_1080P
)
MOVIE_PROFILE = QualityProfile(
    kind="movie", min_quality=q.HDTV_720P, max_quality=q.REMUX_2160P, cutoff=q.BLURAY_1080P
)
EPISODES = (
    *(Episode(100 + n, 1, n) for n in (1, 2, 3)),
    *(Episode(200 + n, 2, n) for n in (1, 2)),
)
WANTED = frozenset(e.id for e in EPISODES)
EPISODE = "Example.Show.S01E02.1080p.WEB-DL-GRP"


def _tv(**changes) -> TitleContext:
    fields = {
        "unit": Unit("tv", 1, 1),
        "names": ("Example Show",),
        "profile": TV_PROFILE,
        "merged": TV_PROFILE,
        "tvdb_id": 5001,
        "episodes": EPISODES,
        "wanted": WANTED,
    }
    return TitleContext(**{**fields, **changes})


def _movie(**changes) -> TitleContext:
    fields = {
        "unit": Unit("movie", 7),
        "names": ("The Lord of Things",),
        "profile": MOVIE_PROFILE,
        "merged": MOVIE_PROFILE,
        "year": 2014,
        "imdb_id": "tt0123456",
        "wanted": frozenset({7}),
    }
    return TitleContext(**{**fields, **changes})


def _judge(
    name: str,
    ctx: TitleContext | None = None,
    *,
    blocklisted: bool = False,
    free_bytes: int | None = None,
    size: int = 2 * GB,
    **ids,
) -> Verdict:
    ctx = ctx or _tv()
    item = NewznabItem(
        title=name,
        guid="guid-1",
        link="https://indexer.example.invalid/get/1",
        size=size,
        pubdate=POSTED,
        indexer_id=3,
        categories=(5040,),
        grabs=None,
        tvdbid=ids.get("tvdbid"),
        imdbid=ids.get("imdbid"),
        tmdbid=ids.get("tmdbid"),
        tvmazeid=None,
    )
    candidate = build_candidate(item, ctx)
    return evaluate(candidate, ctx, blocklisted=blocklisted, free_bytes=free_bytes)


def _reasons(verdict: Verdict) -> set[Reason]:
    return {r.reason for r in verdict.rejections}


def _as_release(verdict: Verdict) -> Release:
    return Release(
        key=TitleKey("tv", 1),
        guid=verdict.candidate.guid,
        indexer_id=verdict.candidate.indexer_id,
        indexer="Example",
        name=verdict.candidate.name,
        quality=str(verdict.candidate.quality),
        size_bytes=verdict.candidate.size_bytes,
        age_days=0,
        rejections=verdict.rejections,
    )


def test_a_wanted_episode_with_no_file_is_taken() -> None:
    assert _judge(EPISODE).accepted


_AT_CUTOFF = {102: Standing(q.WEBDL_1080P, release_group="OTHER")}


@pytest.mark.parametrize(
    ("name", "ctx", "kwargs", "reason"),
    [
        ("Example.Show.S01E02.480p.WEB-DL-GRP", _tv(), {}, Reason.PROFILE),
        ("Example.Show.S01E02.1080i.HDTV.RawHD-GRP", _tv(), {}, Reason.PROFILE),
        ("Example.Show.S01E02.1080p.BluRay.COMPLETE.BR-DISK-GRP", _tv(), {}, Reason.PROFILE),
        ("Example.Show.S01E02.1080p.Full.BluRay-GRP", _tv(), {}, Reason.PROFILE),
        ("Example.Show.S01E02.sample.1080p.WEB-DL-GRP", _tv(), {"size": 10 * MB}, Reason.SAMPLE),
        ("Other.Thing.S01E02.1080p.WEB-DL-GRP", _tv(), {}, Reason.WRONG_TITLE),
        ("Example.Show.S01E09.1080p.WEB-DL-GRP", _tv(), {}, Reason.NO_EPISODE),
        ("Example.Show.S02E01.1080p.WEB-DL-GRP", _tv(), {}, Reason.WRONG_SEASON),
        (EPISODE, _tv(evicted=frozenset({102}), wanted=WANTED - {102}), {}, Reason.EVICTED),
        (EPISODE, _tv(wanted=WANTED - {102}), {}, Reason.NOT_WANTED),
        (EPISODE, _tv(active=frozenset({102})), {}, Reason.QUEUED),
        (EPISODE, _tv(), {"blocklisted": True}, Reason.BLOCKLISTED),
        (EPISODE, _tv(), {"free_bytes": 2 * GB + 50 * MB}, Reason.NO_SPACE),
        ("Example.Show.S01-S02.1080p.WEB-DL-GRP", _tv(unit=Unit("tv", 1)), {}, Reason.MULTI_SEASON),
        (
            "Example.Show.S01.1080p.WEB-DL-GRP",
            _tv(episodes=(*EPISODES[:2], Episode(103, 1, 3, aired=False))),
            {},
            Reason.NOT_AIRED,
        ),
    ],
)
def test_only_a_comparison_with_the_file_there_lets_a_replacing_grab_take_it(
    name, ctx, kwargs, reason
) -> None:
    # Each case also has a file at the cutoff, so it carries an EXISTING_FILE refusal too
    # where the release is read far enough to be compared.
    verdict = _judge(name, replace(ctx, standings=_AT_CUTOFF), **kwargs)
    assert reason in _reasons(verdict)
    assert not _as_release(verdict).takeable(replace_existing=True)


def test_a_release_no_better_than_the_file_there_is_taken_only_as_a_replacement() -> None:
    verdict = _judge(EPISODE, _tv(standings=_AT_CUTOFF))
    assert [(r.kind, r.reason) for r in verdict.rejections] == [
        (RejectionKind.EXISTING_FILE, Reason.NOT_AN_UPGRADE)
    ]
    release = _as_release(verdict)
    assert not release.takeable()
    assert release.takeable(replace_existing=True)


def test_a_better_release_than_a_file_below_the_cutoff_is_taken() -> None:
    assert _judge(EPISODE, _tv(standings={102: Standing(q.HDTV_720P)})).accepted


def test_a_season_pack_is_refused_when_one_file_in_it_is_already_at_the_cutoff() -> None:
    verdict = _judge("Example.Show.S01.1080p.WEB-DL-GRP", _tv(standings=_AT_CUTOFF), size=6 * GB)
    assert _reasons(verdict) == {Reason.NOT_AN_UPGRADE}


@pytest.mark.parametrize(("file_group", "taken"), [("GRP", True), ("OTHER", False), (None, False)])
def test_a_repack_replaces_only_its_own_groups_file(file_group, taken) -> None:
    standings = {102: Standing(q.WEBDL_1080P, release_group=file_group)}
    verdict = _judge("Example.Show.S01E02.REPACK.1080p.WEB-DL-GRP", _tv(standings=standings))
    assert verdict.accepted is taken


def test_a_refusal_only_the_titles_overrides_make_is_an_override() -> None:
    merged = TV_PROFILE.merged({"refused_terms": ["GRP"]})
    verdict = _judge(EPISODE, _tv(merged=merged))
    assert [(r.kind, r.reason) for r in verdict.rejections] == [
        (RejectionKind.OVERRIDE, Reason.PROFILE)
    ]


def test_a_refusal_the_librarys_profile_makes_too_is_a_profile_one() -> None:
    library = TV_PROFILE.merged({"refused_terms": ["GRP"]})
    verdict = _judge(EPISODE, _tv(profile=library, merged=library.merged({"refused_terms": ["X"]})))
    assert [r.kind for r in verdict.rejections] == [RejectionKind.PROFILE]


def test_an_override_that_allows_more_than_the_library_lets_the_release_through() -> None:
    merged = TV_PROFILE.merged({"max_quality": q.WEBDL_2160P})
    assert _judge("Example.Show.S01E02.2160p.WEB-DL-GRP", _tv(merged=merged)).accepted


def test_the_size_limit_counts_every_episode_of_a_pack() -> None:
    sized = TV_PROFILE.merged({"max_mb_per_minute": 100})
    ctx = _tv(profile=sized, merged=sized, runtime_minutes=45)
    pack = 3 * 45 * 60 * MB  # 60 MB a minute across three episodes
    assert _judge("Example.Show.S01.1080p.WEB-DL-GRP", ctx, size=pack).accepted
    assert _reasons(_judge(EPISODE, ctx, size=pack)) == {Reason.PROFILE}


def test_an_alias_names_the_title() -> None:
    assert _judge("Muster.Serie.S01E02.1080p.WEB-DL-GRP", _tv(aliases=("Muster Serie",))).accepted


def test_the_indexers_id_for_the_title_stands_in_for_its_name() -> None:
    assert _judge("Exemple.Spectacle.S01E02.1080p.WEB-DL-GRP", tvdbid=5001).accepted


def test_a_release_tagged_with_another_titles_id_is_refused_though_its_name_matches() -> None:
    name = "Example.Show.S01E02.1080p.WEB-DL-GRP"
    ctx = _tv(imdb_id="tt0123456", tmdb_id=77)
    assert _reasons(_judge(name, ctx, tvdbid=9999)) == {Reason.WRONG_TITLE}
    movie = "The.Lord.of.Things.2014.1080p.BluRay.x264-GRP"
    assert _reasons(_judge(movie, _movie(), imdbid="7654321")) == {Reason.WRONG_TITLE}
    assert _reasons(_judge(movie, _movie(tmdb_id=77), tmdbid=4242)) == {Reason.WRONG_TITLE}


def test_an_episodes_own_imdb_or_tmdb_id_does_not_refuse_a_show_named_right() -> None:
    # Indexers tag a post of one episode with that episode's id, which is not the show's.
    name = "Example.Show.S01E02.1080p.WEB-DL-GRP"
    ctx = _tv(imdb_id="tt0123456", tmdb_id=77)
    assert _judge(name, ctx, imdbid="7654321").accepted
    assert _judge(name, ctx, tmdbid=4242).accepted
    assert _judge(name, ctx, imdbid="7654321", tvdbid=5001).accepted


def test_an_id_the_title_has_no_counterpart_for_does_not_refuse_a_release_named_right() -> None:
    name = "Example.Show.S01E02.1080p.WEB-DL-GRP"
    assert _judge(name, imdbid="7654321").accepted  # the title has no imdb id to disagree with
    assert _judge(name, tvdbid=0).accepted  # 0 is an indexer's way of saying none


def test_a_show_named_with_its_year_matches_that_year_only() -> None:
    ctx = _tv(names=("Example Show (2019)",), year=2019)
    assert _judge("Example.Show.2019.S01E02.1080p.WEB-DL-GRP", ctx).accepted
    assert _reasons(_judge("Example.Show.2003.S01E02.1080p.WEB-DL-GRP", ctx)) == {
        Reason.WRONG_TITLE
    }


def test_a_movie_of_another_year_is_refused_unless_the_indexer_tags_it_with_its_id() -> None:
    name = "The.Lord.of.Things.2015.1080p.BluRay.x264-GRP"
    assert _judge("The.Lord.of.Things.2014.1080p.BluRay.x264-GRP", _movie()).accepted
    assert _reasons(_judge(name, _movie())) == {Reason.WRONG_TITLE}
    assert _judge(name, _movie(), imdbid="0123456").accepted


@pytest.mark.parametrize(
    ("year", "released", "namesakes", "taken"),
    [
        (2015, {2014, 2015}, set(), True),
        (2013, {2013, 2014}, {2010}, True),
        (2015, {2014}, set(), False),  # the film was never released that year
        (2016, {2014, 2016}, set(), False),
        (2015, {2015}, None, False),
        (2015, {2015}, {2015}, False),
        (2015, {2015}, {2016}, False),  # or that one, posted a year early
    ],
)
def test_a_movie_a_year_off_is_taken_only_when_it_was_released_then_and_has_no_namesake(
    year, released, namesakes, taken
) -> None:
    ctx = _movie(
        release_years=frozenset(released),
        namesake_years=None if namesakes is None else frozenset(namesakes),
    )
    assert _judge(f"The.Lord.of.Things.{year}.1080p.BluRay.x264-GRP", ctx).accepted is taken


@pytest.mark.parametrize(("imdb", "taken"), [("tt0123456", True), ("tt7654321", False)])
def test_a_movie_a_year_off_is_taken_when_its_name_carries_the_films_id(imdb, taken) -> None:
    name = f"The.Lord.of.Things.2015.{{imdb-{imdb}}}.1080p.BluRay.x264-GRP"
    assert _judge(name, _movie()).accepted is taken


def test_a_movie_with_its_file_at_the_cutoff_is_not_taken_again() -> None:
    ctx = _movie(standings={7: Standing(q.BLURAY_1080P)})
    verdict = _judge("The.Lord.of.Things.2014.1080p.BluRay.x264-GRP", ctx)
    assert _reasons(verdict) == {Reason.NOT_AN_UPGRADE}


def test_enough_free_space_lets_it_through() -> None:
    assert _judge(EPISODE, free_bytes=2 * GB + 100 * MB).accepted


def test_an_unreadable_name_is_refused_even_when_tagged_with_the_titles_id() -> None:
    verdict = _judge("3f2b9c1d7e8a4b6c9d0e1f2a3b4c5d6e", _movie(), imdbid="0123456")
    assert _reasons(verdict) == {Reason.UNPARSED}


def test_a_movie_disc_is_refused() -> None:
    verdict = _judge("The.Lord.of.Things.2014.1080p.BluRay.COMPLETE.BR-DISK-GRP", _movie())
    assert _reasons(verdict) == {Reason.PROFILE}


@pytest.mark.parametrize(("file_group", "taken"), [("Grp", True), ("OTHER", False)])
def test_an_anime_v2_replaces_only_its_own_groups_file(file_group, taken) -> None:
    ctx = _tv(
        series_type="anime",
        episodes=(Episode(117, 1, 17, absolute=17),),
        wanted=frozenset({117}),
        standings={117: Standing(q.HDTV_1080P, release_group=file_group)},
    )
    assert _judge("[Grp] Example Show - 17v2 [1080p]", ctx).accepted is taken


def test_a_release_of_unknown_size_passes_the_size_limit() -> None:
    sized = TV_PROFILE.merged({"min_mb_per_minute": 1})
    assert _judge(EPISODE, _tv(profile=sized, merged=sized, runtime_minutes=45), size=0).accepted
