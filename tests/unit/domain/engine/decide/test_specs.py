"""The decision rules: what a release is refused for, and which refusals a replacing grab may pass."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from mediaman.domain.engine.api import Rejection, RejectionKind, Release, TitleKey
from mediaman.domain.engine.decide.candidate import build_candidate
from mediaman.domain.engine.decide.profiles import file_standing
from mediaman.domain.engine.decide.specs import a_surer_may_come, evaluate
from mediaman.domain.engine.decide.types import (
    Episode,
    GroupRecord,
    Reason,
    TitleContext,
    Unit,
    Verdict,
)
from mediaman.domain.engine.decide.whose import Show, Told, Whose
from mediaman.domain.engine.indexers.newznab import NewznabItem
from mediaman.domain.engine.release import quality as q
from mediaman.domain.engine.release.profile import QualityProfile
from mediaman.domain.engine.release.upgrade import Standing

MB = 1024 * 1024
GB = 1024 * MB
#: When the 2014 film of ``_movie`` was new.
_IN_2014 = datetime(2014, 3, 1, tzinfo=UTC)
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
        ("Example.Show.S01E02.480p.WEB-DL-GRP", _tv(), {}, Reason.PICTURE),
        ("Example.Show.S01E02.1080i.HDTV.RawHD-GRP", _tv(), {}, Reason.RAW_DISC),
        ("Example.Show.S01E02.1080p.BluRay.COMPLETE.BR-DISK-GRP", _tv(), {}, Reason.RAW_DISC),
        ("Example.Show.S01E02.1080p.Full.BluRay-GRP", _tv(), {}, Reason.RAW_DISC),
        ("Example.Show.S01E02.sample.1080p.WEB-DL-GRP", _tv(), {"size": 10 * MB}, Reason.SAMPLE),
        ("Other.Thing.S01E02.1080p.WEB-DL-GRP", _tv(), {}, Reason.WRONG_TITLE),
        ("Example.Show.S01E09.1080p.WEB-DL-GRP", _tv(), {}, Reason.NO_EPISODE),
        ("Example.Show.S02E01.1080p.WEB-DL-GRP", _tv(), {}, Reason.WRONG_SEASON),
        (EPISODE, _tv(evicted=frozenset({102}), wanted=WANTED - {102}), {}, Reason.EVICTED),
        (EPISODE, _tv(wanted=WANTED - {102}), {}, Reason.NOT_WANTED),
        (EPISODE, _tv(active=frozenset({102})), {}, Reason.QUEUED),
        (EPISODE, _tv(), {"blocklisted": True}, Reason.BLOCKLISTED),
        (EPISODE, _tv(), {"free_bytes": 2 * GB + 50 * MB}, Reason.NO_SPACE),
        (
            "Example.Show.S01-S02.1080p.WEB-DL-GRP",
            _tv(unit=Unit("tv", 1), standings={201: Standing(q.WEBDL_1080P)}),
            {},
            Reason.MULTI_SEASON,
        ),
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
        (RejectionKind.OVERRIDE, Reason.REFUSED_WORD)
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
    assert _reasons(_judge(EPISODE, ctx, size=pack)) == {Reason.SIZE}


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
    assert _reasons(verdict) == {Reason.RAW_DISC}


@pytest.mark.parametrize(("file_group", "taken"), [("Grp", True), ("OTHER", False)])
def test_an_anime_v2_replaces_only_its_own_groups_file(file_group, taken) -> None:
    ctx = _tv(
        series_type="anime",
        episodes=(Episode(117, 1, 17, absolute=17),),
        wanted=frozenset({117}),
        standings={117: Standing(q.WEBDL_1080P, release_group=file_group)},
    )
    assert _judge("[Grp] Example Show - 17v2 [1080p]", ctx).accepted is taken


def test_a_release_of_unknown_size_passes_the_size_limit() -> None:
    sized = TV_PROFILE.merged({"min_mb_per_minute": 1})
    assert _judge(EPISODE, _tv(profile=sized, merged=sized, runtime_minutes=45), size=0).accepted


# Anything any quality allows, so that only the disc rule can refuse.
_ANY_QUALITY = QualityProfile(
    kind="tv", min_quality=q.SDTV, max_quality=q.REMUX_2160P, cutoff=q.BLURAY_1080P
)


@pytest.mark.parametrize(
    ("name", "disc"),
    [
        ("Example.Show.S01.1080p.BluRay.AVC.DTS-HD.MA.5.1-GRP", True),
        ("Example.Show.S01.COMPLETE.BLURAY-GRP", True),
        ("Example.Show.S01.D1.1080p.BluRay.AVC-GRP", True),
        ("Example.Show.S01.2160p.UHD.BluRay.HEVC.TrueHD-GRP", True),
        ("Example.Show.S02.NTSC.DVD9-GRP", True),
        ("Example.Show.S02.PAL.DVD9-GRP", True),
        ("Example.Show.S02.NTSC.DVDR-GRP", True),
        ("Example.Show.S02.GERMAN.DL.COMPLETE.BLURAY-GRP", True),
        ("Example.Show.S02.GERMAN.DL.1080p.BluRay.x264-GRP", False),
        ("Example.Show.S02.DVDRip.x264-GRP", False),
        ("[Grp] Example Show S02 [BluRay 1080p HEVC 10bit AAC]", False),
        ("[Grp] Example Show (Season 2) [1080p][BluRay][HEVC]", False),
        ("[Grp] Example Show S02 [BluRay 1080p AVC AAC]", False),
        ("Example.Show.S02.1080p.BluRay.AVC.AAC2.0-GRP", False),
        # A group in brackets signs an encode, unless the name says it is a disc.
        ("[Grp] Example Show S02 [BluRay 1080p AVC]", False),
        ("[Grp] Example Show S02 [BluRay 2160p HEVC 10bit]", False),
        ("[Grp] Example Show S02 [BluRay][HEVC]", False),
        ("[Grp] Example Show S02 [COMPLETE BLURAY AVC]", True),
        ("[Grp] Example Show S02 [BluRay 1080p AVC ISO]", True),
        ("[Grp] Example Show S02 [BDMV]", True),
        ("[Grp] Example Show S02 [BDISO 1080p AVC]", True),
        ("[Grp] Example Show S02 [BD ISO 1080p]", True),
        ("Example.Show.S01.1080p.BluRay.REMUX.AVC.DTS-HD.MA.5.1-GRP", False),
        ("Example.Show.S01.1080p.BluRay.x264.DTS-HD.MA-GRP", False),
        ("Example.Show.S01.Complete.1080p.BluRay.10bit.DDP5.1-GRP", False),
        ("[Grp] Example Show S1 [BD 1080p AVC]", False),
        ("[Grp] Example Show S1 (Blu-ray 1080p AVC FLAC)", False),
        # A disc holds several episodes: one named alone is a remux that does not say so.
        ("Example.Show.S01E02.1080p.BluRay.AVC.DTS-HD.MA.5.1-GRP", False),
    ],
)
def test_a_shows_raw_disc_set_is_refused(name, disc) -> None:
    ctx = _tv(
        unit=Unit("tv", 1),
        profile=_ANY_QUALITY,
        merged=_ANY_QUALITY,
        series_type="anime" if name.startswith("[") else "standard",
    )
    assert (Reason.RAW_DISC in _reasons(_judge(name, ctx))) is disc


@pytest.mark.parametrize(
    ("tags", "taken"),
    [
        ("MULTi.VF.VOSTFR", False),
        ("FRENCH", False),
        ("DUAL", True),
        ("Dual.Audio", True),
        ("MULTi", True),
    ],
)
def test_a_show_in_japanese_wanted_in_english_takes_only_what_may_hold_english(tags, taken) -> None:
    profile = TV_PROFILE.merged(
        {"preferred_language": "en", "refuse_without_preferred_language": True}
    )
    ctx = _tv(profile=profile, merged=profile, original_language="ja")
    assert _judge(f"Example.Show.S01E02.{tags}.1080p.WEB-DL-GRP", ctx).accepted is taken


_EN_WANTED = TV_PROFILE.merged({"preferred_language": "en"})
_EQUAL = "Example.Show.S01E02.ENGLISH.720p.WEB-DL-NEW"
_BETTER = "Example.Show.S01E02.ENGLISH.1080p.WEB-DL-NEW"
_DUAL_FILE = "Example.Show.S01E02.Dual.Audio.720p.WEB-DL-OLD"
# Untagged, so in Japanese: known to hold no English.
_BETTER_JA = "Example.Show.S01E02.1080p.WEB-DL-NEW"


@pytest.mark.parametrize(
    ("stored", "file_name", "quality", "offered", "taken"),
    [
        # What the name says today counts, not what was stored of it.
        (["multi"], _DUAL_FILE, "WEBDL-720p", _EQUAL, False),
        (["unknown"], "Example.Show.S01E02.720p.WEB.DUAL-OLD", "WEBDL-720p", _EQUAL, False),
        # What the file holds cannot be told: language alone never gives it up.
        (["multi"], None, "WEBDL-720p", _EQUAL, False),
        (["multi", "es"], "Example.Show.S01E02.MULTi.SPANISH-OLD", "WEBDL-720p", _EQUAL, False),
        (["multi", "es"], None, "WEBDL-1080p", _BETTER, False),
        # Nor does a better picture known to lack it.
        (["multi"], None, "WEBDL-720p", _BETTER_JA, False),
        (["multi", "es"], None, "WEBDL-720p", _BETTER_JA, False),
        (["multi"], None, "WEBDL-720p", "Example.Show.S01E02.PROPER.720p.WEB-DL-OLD", False),
        # A better picture that may hold it, or a language known to be wrong, still does.
        (["multi"], None, "WEBDL-720p", _BETTER, True),
        (["multi", "es"], None, "WEBDL-720p", _BETTER, True),
        (["multi"], None, "WEBDL-720p", "Example.Show.S01E02.MULTi.1080p.WEB-DL-NEW", True),
        (["multi"], None, "WEBDL-720p", "Example.Show.S01E02.DUAL.1080p.WEB-DL-NEW", True),
        (["en"], None, "WEBDL-720p", _BETTER_JA, False),
        (["fr"], None, "WEBDL-720p", _BETTER_JA, True),
        (["fr"], "Example.Show.S01E02.FRENCH.720p.WEB-DL-OLD", "WEBDL-720p", _EQUAL, True),
        (["unknown"], None, "WEBDL-720p", _EQUAL, True),
    ],
)
def test_a_stored_file_is_replaced_for_its_language_only_when_that_is_known(
    stored, file_name, quality, offered, taken
) -> None:
    row = {
        "quality_known": 1,
        "quality_name": quality,
        "revision_version": 1,
        "revision_real": 0,
        "languages": json.dumps(stored),
        "release_group": "OLD",
        "release_title": file_name,
    }
    ctx = _tv(
        profile=_EN_WANTED,
        merged=_EN_WANTED,
        original_language="ja",
        standings={102: file_standing(row, _EN_WANTED, "ja")},
    )
    assert _judge(offered, ctx).accepted is taken


@pytest.mark.parametrize(("number", "taken"), [(2, True), (3, False)])
def test_an_episode_with_its_own_length_is_sized_by_it(number, taken) -> None:
    sized = TV_PROFILE.merged({"max_mb_per_minute": 50})
    show = Show(
        "Example Show",
        minutes=45,
        episodes={(1, 2): Told(minutes=90), (1, 3): Told()},
    )
    ctx = _tv(profile=sized, merged=sized, runtime_minutes=45, show=show)
    verdict = _judge(f"Example.Show.S01E0{number}.1080p.WEB-DL-GRP", ctx, size=3600 * MB)
    assert verdict.accepted is taken


def test_an_episode_titled_trailer_is_taken():
    assert _judge("Example.Show.S01E02.Trailer.1080p.WEB-DL-GRP", _tv()).accepted


# --- Language -------------------------------------------------------------

_NAMED_AND_ORIGINAL = TV_PROFILE.merged(
    {"preferred_language": "en", "prefer_original_language": True}
)


@pytest.mark.parametrize("original", ["fr", "ja"])
@pytest.mark.parametrize(
    "profile",
    [TV_PROFILE, _EN_WANTED, _NAMED_AND_ORIGINAL],
    ids=["no language", "english", "english and original"],
)
def test_only_a_third_language_alone_is_refused(profile, original) -> None:
    own = {"fr": "FRENCH", "ja": "JAPANESE"}[original]
    ctx = _tv(profile=profile, merged=profile, original_language=original)
    # A home that names no language wants the original, so English is a third one there.
    english = profile.preferred_language == "en"
    for tags, taken in (
        ("ENGLISH.", english),
        (f"{own}.", True),
        (f"{own}.ENGLISH.", True),
        ("MULTi.", True),
        ("", True),
        ("GERMAN.", False),
    ):
        verdict = _judge(f"Example.Show.S01E02.{tags}1080p.WEB-DL-GRP", ctx)
        assert verdict.accepted is taken, (tags, verdict.rejections)


@pytest.mark.parametrize("original", [None, "xx", "zxx"])
def test_no_language_is_third_to_a_title_of_no_known_original(original) -> None:
    ctx = _tv(original_language=original)
    assert _judge("Example.Show.S01E02.GERMAN.1080p.WEB-DL-GRP", ctx).accepted


def test_a_third_language_copy_is_offered_for_a_person_to_pick() -> None:
    verdict = _judge("Example.Show.S01E02.GERMAN.1080p.WEB-DL-GRP", _tv(original_language="ja"))
    release = _as_release(verdict)
    assert not release.takeable(replace_existing=True)
    assert release.takeable(replace_existing=True, picked=True)


def test_a_persons_pick_in_a_third_language_is_taken() -> None:
    ctx = _tv(original_language="ja", chosen=frozenset({(3, "guid-1")}))
    assert _judge("Example.Show.S01E02.GERMAN.1080p.WEB-DL-GRP", ctx).accepted


_COPIES = ("", "ENGLISH.", "FRENCH.", "FRENCH.ENGLISH.", "MULTi.", "DUAL.", "GERMAN.")


# A new home upgrades up to Bluray, so its 1080p web files may still be replaced.
_INSTALLED_CUTOFF = {"cutoff": q.BLURAY_1080P}


def _file_of(name: str, profile: QualityProfile, original: str) -> Standing:
    row = {
        "quality_known": 1,
        "quality_name": "WEBDL-720p" if ".720p." in name else "WEBDL-1080p",
        "revision_version": 1,
        "revision_real": 0,
        "languages": '["unknown"]',
        "release_group": "GRP",
        "release_title": name,
    }
    return file_standing(row, profile, original)


@pytest.mark.parametrize("original", ["en", "fr", "ja"])
@pytest.mark.parametrize(
    "profile",
    [TV_PROFILE, _EN_WANTED, _NAMED_AND_ORIGINAL],
    ids=["no language", "english", "english and original"],
)
def test_no_two_copies_replace_each_other_in_turn(profile, original) -> None:
    profile = profile.merged(_INSTALLED_CUTOFF)
    names = [
        f"Example.Show.S01E02.{tags}{size}.WEB-DL-GRP"
        for tags in _COPIES
        for size in ("720p", "1080p")
    ]
    replaces = {
        here: {
            offered
            for offered in names
            if _judge(
                offered,
                _tv(
                    profile=profile,
                    merged=profile,
                    original_language=original,
                    standings={102: _file_of(here, profile, original)},
                ),
            ).accepted
        }
        for here in names
    }
    left = dict(replaces)
    # Peeled from the ends: what is left after it replaces itself through others.
    while ends := [name for name, others in left.items() if not others & left.keys()]:
        for name in ends:
            del left[name]
    assert not left


@pytest.mark.parametrize("profile", [_EN_WANTED, _NAMED_AND_ORIGINAL], ids=["english", "both"])
@pytest.mark.parametrize("tags", ["FRENCH.", "GERMAN.", ""])
def test_an_english_file_is_never_swapped_for_another_language(profile, tags) -> None:
    profile = profile.merged(_INSTALLED_CUTOFF)
    ctx = _tv(
        profile=profile,
        merged=profile,
        original_language="fr",
        standings={102: _file_of("Example.Show.S01E02.ENGLISH.720p.WEB-DL-GRP", profile, "fr")},
    )
    assert not _judge(f"Example.Show.S01E02.{tags}1080p.WEB-DL-GRP", ctx).accepted


def test_a_dub_already_here_is_neither_marked_nor_fetched_again() -> None:
    # A home that names no language now takes no English dub, but keeps the one it has.
    profile = TV_PROFILE.merged(_INSTALLED_CUTOFF)
    assert not profile.is_foreign(["en"], "ja")
    there = _file_of("Example.Show.S01E02.ENGLISH.1080p.WEB-DL-GRP", profile, "ja")
    ctx = _tv(profile=profile, merged=profile, original_language="ja", standings={102: there})
    assert not _judge("Example.Show.S01E02.1080p.WEB-DL-NEW", ctx).accepted


@pytest.mark.parametrize("original", ["xx", "zxx"])
def test_a_file_of_a_title_with_no_language_is_never_a_dub(original) -> None:
    assert not TV_PROFILE.is_foreign(["de"], original)


# --- Size -----------------------------------------------------------------

MB = 1024 * 1024
_REMUXES = TV_PROFILE.merged({"max_quality": q.REMUX_2160P})


def _sized(name: str, mb: float, **changes) -> Verdict:
    fields = {"runtime_minutes": 40, "profile": _REMUXES, "merged": _REMUXES, **changes}
    return _judge(name, _tv(**fields), size=int(mb * MB))


@pytest.mark.parametrize(
    ("quality", "per_minute", "taken"),
    [
        ("720p.WEB-DL", 2.9, False),
        ("720p.WEB-DL", 3, True),
        ("720p.WEB-DL", 150, True),
        ("720p.WEB-DL", 151, False),
        ("1080p.WEB-DL", 2, False),
        ("1080p.WEB-DL", 4, True),
        ("1080p.WEB-DL", 301, False),
        ("2160p.WEB-DL", 9, False),
        ("2160p.WEB-DL", 500, True),
        ("2160p.WEB-DL", 501, False),
        ("1080p.BluRay.REMUX", 700, True),
        ("1080p.BluRay.REMUX", 2, False),
    ],
)
def test_a_size_no_copy_of_its_picture_has_is_refused(quality, per_minute, taken) -> None:
    verdict = _sized(f"Example.Show.S01E02.{quality}-GRP", per_minute * 40)
    assert verdict.accepted is taken, verdict.rejections
    release = _as_release(verdict)
    assert release.takeable(replace_existing=True, picked=True)


@pytest.mark.parametrize(("limit", "per_minute"), [("min", 2), ("max", 400)])
def test_the_homes_own_limit_takes_the_place_of_ours(limit, per_minute) -> None:
    own = _REMUXES.merged({f"{limit}_mb_per_minute": {"min": 1, "max": 500}[limit]})
    assert _sized(EPISODE, per_minute * 40, profile=own, merged=own).accepted


@pytest.mark.parametrize(
    "changes",
    [{"runtime_minutes": None}, {"chosen": frozenset({(3, "guid-1")})}],
    ids=["no running time", "a persons pick"],
)
def test_a_size_is_not_judged_without_a_time_or_over_a_persons_pick(changes) -> None:
    assert _sized(EPISODE, 40, **changes).accepted


def test_a_release_of_no_stated_size_or_a_special_is_not_judged() -> None:
    assert _sized(EPISODE, 0).accepted
    special = _tv(
        unit=Unit("tv", 1),
        runtime_minutes=40,
        episodes=(Episode(9, 0, 1),),
        wanted=frozenset({9}),
    )
    assert _judge("Example.Show.S00E01.1080p.WEB-DL-GRP", special, size=40 * MB).accepted


def test_a_pack_is_sized_by_all_it_holds() -> None:
    pack = "Example.Show.S01.1080p.WEB-DL-GRP"
    # Three episodes: under the ceiling over all of them, far over it by one.
    assert _sized(pack, 20_000).accepted
    assert not _sized(pack, 400).accepted


def test_a_shows_own_length_of_an_episode_is_used() -> None:
    show = Show("Example Show", minutes=40, episodes={(1, 2): Told(minutes=10)})
    assert _sized("Example.Show.S01E02.1080p.WEB-DL-GRP", 50, show=show).accepted


# --- A copy to take only where there is no other --------------------------

_THIN_COPY = "Example.Show.S01E02.1080p.WEB-DL-THIN"
_SUBTITLED = "Example.Show.S01E02.VOSTFR.1080p.WEB-DL-GRP"


@pytest.mark.parametrize(("name", "mb"), [(_THIN_COPY, 250), (_SUBTITLED, 2000)])
def test_such_a_copy_is_taken_alone_but_never_replaces_a_file(name, mb) -> None:
    assert _sized(name, mb).accepted
    assert not _sized(name, mb, standings={102: Standing(q.WEBDL_720P)}).accepted
    # A file marked as dubbed is of no use as it is.
    assert _sized(name, mb, dubbed=frozenset({102})).accepted
    # A person may still have it.
    picked = _sized(name, mb, standings={102: Standing(q.WEBDL_720P)})
    assert _as_release(picked).takeable(replace_existing=True)


@pytest.mark.parametrize(
    "changes",
    [
        {"series_type": "anime", "episodes": (Episode(102, 1, 2, absolute=2),)},
        {"runtime_minutes": None},
    ],
    ids=["anime", "no running time"],
)
def test_a_small_file_is_not_called_thin_where_that_cannot_be_told(changes) -> None:
    verdict = _sized(_THIN_COPY, 250, standings={102: Standing(q.WEBDL_720P)}, **changes)
    assert verdict.accepted, verdict.rejections


@pytest.mark.parametrize(
    "changes",
    [
        {"original_language": "fr"},
        {"profile": TV_PROFILE.merged({"preferred_language": "fr"})},
    ],
    ids=["french original", "french asked"],
)
def test_french_subtitles_are_fine_where_french_is_wished(changes) -> None:
    changes = {**changes, "merged": changes.get("profile", _REMUXES)}
    verdict = _sized(_SUBTITLED, 2000, standings={102: Standing(q.WEBDL_720P, sound=1)}, **changes)
    assert verdict.accepted, verdict.rejections


def _anime(name: str, **changes) -> Verdict:
    episodes = (Episode(102, 1, 2, absolute=2),)
    return _judge(name, _tv(series_type="anime", episodes=episodes, **changes))


@pytest.mark.parametrize(
    ("name", "raw"),
    [
        ("[Someone-Raws] Example Show - 02", True),
        ("[Someone-RAW] Example Show - 02", True),
        ("[SomeoneRaws] Example Show - 02", True),
        ("Example Show - 02 [RAW]", True),
        ("[Erai-raws] Example Show - 02", False),
        ("[EraiRaws] Example Show - 02", False),
        ("[Straw] Example Show - 02", False),
        ("[Someone] Example Show - 02", False),
    ],
)
def test_a_raw_anime_copy_never_replaces_a_file(name, raw) -> None:
    name = f"{name} [1080p][WEB-DL]"
    assert _anime(name).accepted
    there = {"standings": {102: Standing(q.WEBDL_720P)}}
    assert _anime(name, **there).accepted is not raw


def test_dolby_vision_alone_never_replaces_a_file() -> None:
    alone = "Example.Show.S01E02.1080p.DV.WEB-DL-GRP"
    there = {"standings": {102: Standing(q.WEBDL_720P)}}
    assert _sized(alone, 2000).accepted
    assert not _sized(alone, 2000, **there).accepted
    # A dub is not watched at all, so wrong colours are still better.
    assert _sized(alone, 2000, dubbed=frozenset({102})).accepted
    assert _sized("Example.Show.S01E02.1080p.DV.HDR.WEB-DL-GRP", 2000, **there).accepted
    # A person may still have it.
    assert _as_release(_sized(alone, 2000, **there)).takeable(replace_existing=True)


@pytest.mark.parametrize(
    ("tags", "mb_a_minute", "thin"),
    [
        ("1080p.WEB-DL.x265", 9.8, False),
        ("1080p.WEB-DL.H.265", 6, False),
        ("1080p.WEB-DL.HEVC", 5.9, True),
        ("1080p.WEB-DL.AV1", 9, False),
        ("720p.WEB-DL.x265", 3, False),
        ("720p.WEB-DL.h265", 2.9, True),
        ("1080p.WEB-DL.x264", 9.8, True),
        ("1080p.WEB-DL", 9.8, True),
        ("720p.WEB-DL.x264", 4.9, True),
        ("2160p.WEB-DL.x265", 24, True),
    ],
)
def test_a_copy_in_a_leaner_codec_is_thin_only_at_a_smaller_size(tags, mb_a_minute, thin) -> None:
    name = f"Example.Show.S01E02.{tags}-GRP"
    there = {"standings": {102: Standing(q.SDTV)}}
    assert _sized(name, mb_a_minute * 40, **there).accepted is not thin


@pytest.mark.parametrize(("sound", "taken"), [(2, True), (1, True), (0, False)])
def test_a_thin_copy_replaces_a_file_only_for_a_better_language(sound, taken) -> None:
    profile = _REMUXES.merged({"preferred_language": "de"})
    there = Standing(q.WEBDL_1080P, score=-100 if sound else 100, sound=sound)
    name = "Example.Show.S01E02.GERMAN.1080p.WEB-DL-THIN"
    ours = {"original_language": "ja", "profile": profile, "merged": profile}
    assert _sized(name, 250, standings={102: there}, **ours).accepted is taken


# --- Every reason, each with its code and its words ---------------------------

FILM = "The.Lord.of.Things.2014"


def _small_max(**changes) -> TitleContext:
    small = MOVIE_PROFILE.merged({"max_mb_per_minute": 1})
    return _movie(profile=small, merged=small, runtime_minutes=100, **changes)


def _there(**standing) -> TitleContext:
    return _tv(standings={102: Standing(**{"quality": q.HDTV_720P, **standing})})


def _merged(**override) -> TitleContext:
    return _tv(merged=TV_PROFILE.merged(override))


_AT_LEAST = TV_PROFILE.merged({"min_mb_per_minute": 500})

_CASES = [
    (Reason.UNPARSED, "3f2b9c1d7e8a4b6c9d0e1f2a3b4c5d6e", _movie(), {}),
    (Reason.WRONG_TITLE, "Other.Thing.S01E02.1080p.WEB-DL-GRP", _tv(), {}),
    (Reason.NO_EPISODE, "Example.Show.S01E09.1080p.WEB-DL-GRP", _tv(), {}),
    (Reason.WRONG_SEASON, "Example.Show.S02E01.1080p.WEB-DL-GRP", _tv(), {}),
    (Reason.PICTURE, "Example.Show.S01E02.480p.WEB-DL-GRP", _tv(), {}),
    (Reason.UNKNOWN_PICTURE, f"{FILM}-GRP", _movie(), {}),
    (Reason.CINEMA_RECORDING, f"{FILM}.HDCAM.x264-GRP", _movie(), {}),
    (Reason.RAW_DISC, f"{FILM}.1080p.BluRay.COMPLETE.BR-DISK-GRP", _movie(), {}),
    (Reason.DOLBY_VISION, "Example.Show.S01E02.DV.1080p.WEB-DL-GRP",
     _merged(dolby_vision_allowed=False), {}),
    (Reason.REFUSED_WORD, EPISODE, _merged(refused_terms=["GRP"]), {}),
    (Reason.LANGUAGE, "Example.Show.S01E02.GERMAN.1080p.WEB-DL-GRP",
     _tv(original_language="en"), {}),
    (Reason.TOO_SMALL, "Example.Show.S01E02.1080p.WEB-DL-GRP",
     _tv(profile=_AT_LEAST, merged=_AT_LEAST, runtime_minutes=40), {}),
    (Reason.SIZE, f"{FILM}.1080p.BluRay-GRP", _small_max(), {}),
    (Reason.SUBTITLE_PACK, f"{FILM}.SUBPACK.1080p.BluRay-GRP", _movie(), {}),
    (Reason.HARDCODED_SUBTITLES, f"{FILM}.HC.1080p.WEBRip-GRP", _movie(), {}),
    (Reason.THREE_D, f"{FILM}.3D.1080p.BluRay-GRP", _movie(), {}),
    (Reason.UPSCALED, f"{FILM}.AI.Upscaled.1080p.BluRay-GRP", _movie(), {}),
    (Reason.PASSWORD, f"{FILM}.1080p.BluRay.Passworded-GRP", _movie(), {}),
    (Reason.PROGRAM, f"{FILM}.1080p.BluRay.x264.exe", _movie(), {}),
    (Reason.EXTRAS, f"{FILM}.Extras.1080p.BluRay-GRP", _movie(), {}),
    (Reason.PART_SEASON, "Example.Show.S01.Vol.2.1080p.WEB-DL-GRP", _tv(), {}),
    (Reason.SAMPLE, "Example.Show.S01E02.sample.1080p.WEB-DL-GRP", _tv(), {"size": 10 * MB}),
    (Reason.MULTI_SEASON, "Example.Show.S01-S02.1080p.WEB-DL-GRP",
     _tv(unit=Unit("tv", 1), standings={201: Standing(q.WEBDL_1080P)}), {}),
    (Reason.NOT_AIRED, "Example.Show.S01.1080p.WEB-DL-GRP",
     _tv(episodes=(*EPISODES[:2], Episode(103, 1, 3, aired=False))), {}),
    (Reason.BEFORE_HOME, f"{FILM}.1080p.WEB-DL-GRP",
     _movie(home_at=_IN_2014 + timedelta(days=30), read_at=_IN_2014), {}),
    (Reason.BEFORE_AIRED, EPISODE,
     _tv(episodes=(Episode(102, 1, 2, aired_at=POSTED + timedelta(days=400)),)), {}),
    (Reason.EVICTED, EPISODE, _tv(evicted=frozenset({102}), wanted=WANTED - {102}), {}),
    (Reason.NOT_WANTED, EPISODE, _tv(wanted=WANTED - {102}), {}),
    (Reason.QUEUED, EPISODE, _tv(active=frozenset({102})), {}),
    (Reason.NOT_AN_UPGRADE, EPISODE, _tv(standings=_AT_CUTOFF), {}),
    (Reason.SAME_RELEASE, EPISODE, _there(release_name=EPISODE), {}),
    (Reason.COPY_STOPPED, EPISODE, _tv(standings={102: Standing(q.HDTV_720P)},
                                       stopped=frozenset({102})), {}),
    (Reason.FILE_KEPT, EPISODE, _there(left_alone=True), {}),
    (Reason.LESSER_COPY, "Example.Show.S01E02.VOSTFR.1080p.WEB-DL-GRP", _there(), {}),
    (Reason.MAY_BE_ANOTHER, "Other.Thing.S01E02.1080p.WEB-DL-GRP", _there(), {"tvdbid": 5001}),
    (Reason.PASSED_OVER, EPISODE, _tv(standings={102: Standing(q.HDTV_720P)},
                                      chosen_at={102: POSTED.replace(year=2027)}), {}),
    (Reason.DEAD_GROUP, EPISODE,
     _tv(record_of=lambda *_: GroupRecord(frozenset(), 8, 0, POSTED.replace(year=2027).isoformat())),
     {}),
    (Reason.BLOCKLISTED, EPISODE, _tv(), {"blocklisted": True}),
    (Reason.NO_SPACE, EPISODE, _tv(), {"free_bytes": 2 * GB}),
]  # fmt: skip


@pytest.mark.parametrize(("reason", "name", "ctx", "kwargs"), _CASES, ids=[c[0] for c in _CASES])
def test_each_reason_is_told_with_its_code_and_words(reason, name, ctx, kwargs) -> None:
    verdict = _judge(name, ctx, **kwargs)
    told = {r.reason: r for r in verdict.rejections}
    assert reason in told
    text, short = told[reason].text, told[reason].short
    # A part of a sentence for a person, not a setting's key or a quality's name.
    assert text and "_" not in text and "-1080p" not in text
    assert 1 <= len(short.split()) <= 3 and "_" not in short


def test_no_reason_is_without_a_case() -> None:
    # The others are told elsewhere: the two doubts need a namesake, and the last three a waiting
    # choice, the room of a search and what may be removed for it.
    elsewhere = {
        Reason.GROUP_DOUBT,
        Reason.SEASON_DOUBT,
        Reason.CHOICE_WAITS,
        Reason.REPOST,  # the runner's, from what the blocklist says, as is the next
        Reason.LIKE_A_WRONG_ONE,
        Reason.NO_SPARE_ROOM,
        Reason.NO_ROOM,
    }
    assert {c[0] for c in _CASES} | elsewhere == set(Reason)


def test_too_many_others_of_the_group_is_a_reason_of_its_own() -> None:
    ctx = _tv(group_is_of=lambda _group: "Another Show", wary=frozenset({1}))
    candidate = _judge(EPISODE, ctx).candidate
    doubted = replace(candidate, whose=Whose(among=(Show("Example Show", 2001),)))
    verdict = evaluate(doubted, ctx, blocklisted=False, free_bytes=None, every=True)
    assert {Reason.GROUP_DOUBT, Reason.SEASON_DOUBT} <= _reasons(verdict)


_MANY = {
    "merged": MOVIE_PROFILE.merged(
        {
            "max_quality": q.BLURAY_1080P,
            "dolby_vision_allowed": False,
            "refused_terms": ["GRP"],
            "max_mb_per_minute": 1,
            "preferred_language": "de",
            "refuse_without_preferred_language": True,
        }
    ),
    "runtime_minutes": 100,
    "original_language": "en",
}


@pytest.mark.parametrize(
    ("name", "ctx", "reasons"),
    [
        (
            f"{FILM}.DV.2160p.BluRay-GRP",
            _movie(**_MANY),
            {
                Reason.PICTURE,
                Reason.DOLBY_VISION,
                Reason.REFUSED_WORD,
                Reason.LANGUAGE,
                Reason.SIZE,
            },
        ),
        (
            f"{FILM}.AI.Upscaled.HC.1080p.BluRay.Passworded-GRP",
            _movie(),
            {Reason.UPSCALED, Reason.HARDCODED_SUBTITLES, Reason.PASSWORD},
        ),
        (
            EPISODE,
            _tv(standings=_AT_CUTOFF, stopped=frozenset({102})),
            {Reason.COPY_STOPPED, Reason.NOT_AN_UPGRADE},
        ),
    ],
)
def test_every_reason_is_told_when_all_are_asked_for(name, ctx, reasons) -> None:
    candidate = _judge(name, ctx).candidate
    every = evaluate(candidate, ctx, blocklisted=False, free_bytes=None, every=True)
    assert reasons <= _reasons(every)
    assert len(every.rejections) == len(_reasons(every))
    # A search that only needs to know whether it takes the release stops at each rule's first.
    assert len(_judge(name, ctx).rejections) < len(every.rejections)


def test_a_rule_the_library_has_too_stays_the_librarys_beside_one_of_the_titles_own() -> None:
    library = TV_PROFILE.merged({"refused_terms": ["GRP"]})
    ctx = _tv(profile=library, merged=library.merged({"dolby_vision_allowed": False}))
    candidate = _judge("Example.Show.S01E02.DV.1080p.WEB-DL-GRP", ctx).candidate
    every = evaluate(candidate, ctx, blocklisted=False, free_bytes=None, every=True)
    assert {r.reason: r.kind for r in every.rejections} == {
        Reason.DOLBY_VISION: RejectionKind.OVERRIDE,
        Reason.REFUSED_WORD: RejectionKind.PROFILE,
    }


@pytest.mark.parametrize(
    ("name", "can"),
    [
        (f"{FILM}.DV.2160p.BluRay-GRP", True),
        (f"{FILM}.AI.Upscaled.1080p.BluRay-GRP", True),
        (f"{FILM}.AI.Upscaled.1080p.BluRay.Passworded-GRP", False),
    ],
)
def test_a_copy_can_be_chosen_only_where_every_reason_is_one_of_the_homes_rules(name, can) -> None:
    ctx = _movie(**_MANY)
    candidate = _judge(name, ctx).candidate
    every = evaluate(candidate, ctx, blocklisted=False, free_bytes=None, every=True)
    assert _as_release(every).can_choose is can


def test_every_reason_has_its_few_words() -> None:
    assert all(Rejection(RejectionKind.PROFILE, "why", reason).short for reason in Reason)


@pytest.mark.parametrize(("wished", "short"), [("de", "Not in German"), (None, "Wrong language")])
def test_the_few_words_of_a_language_name_the_one_the_home_asks_for(wished, short) -> None:
    profile = TV_PROFILE.merged(
        {"preferred_language": wished, "refuse_without_preferred_language": bool(wished)}
    )
    ctx = _tv(profile=profile, merged=profile, original_language="en")
    verdict = _judge("Example.Show.S01E02.FRENCH.1080p.WEB-DL-GRP", ctx)
    assert {r.short for r in verdict.rejections if r.reason is Reason.LANGUAGE} == {short}


@pytest.mark.parametrize(
    ("name", "days_off", "early"),
    [
        ("The.Lord.of.Things.2014.1080p.WEB-DL-GRP", 15, True),
        ("The.Lord.of.Things.2014.1080p.BluRay.x264-GRP", 40, True),
        ("The.Lord.of.Things.2014.1080p.WEB-DL-GRP", 13, False),
        ("The.Lord.of.Things.2014.1080p.HDTV.x264-GRP", 40, False),
        ("The.Lord.of.Things.2014.1080p.WEB-DL-GRP", None, False),
    ],
)
def test_a_web_or_disc_name_long_before_the_home_date_is_refused(name, days_off, early) -> None:
    home_at = None if days_off is None else _IN_2014 + timedelta(days=days_off)
    verdict = _judge(name, _movie(home_at=home_at, read_at=_IN_2014))

    assert (Reason.BEFORE_HOME in _reasons(verdict)) is early
    picked = _movie(home_at=home_at, read_at=_IN_2014, chosen=frozenset({(3, "guid-1")}))
    assert Reason.BEFORE_HOME not in _reasons(_judge(name, picked))


@pytest.mark.parametrize(
    ("name", "days_after", "early"),
    [
        ("Example.Show.S01E02.1080p.WEB-DL-GRP", 366, True),
        # A season may all go online on one day while the guide dates it week by week.
        ("Example.Show.S01E02.1080p.WEB-DL-GRP", 365, False),
        ("Example.Show.S01E02.1080p.WEB-DL-GRP", None, False),
        # A pack is held to the last of its episodes.
        ("Example.Show.S01.1080p.WEB-DL-GRP", 366, True),
        ("Example.Show.S00E01.1080p.WEB-DL-GRP", 900, False),
    ],
)
def test_a_post_older_than_the_episodes_air_date_is_refused(name, days_after, early) -> None:
    aired = None if days_after is None else POSTED + timedelta(days=days_after)
    episodes = (
        Episode(1, 0, 1, aired_at=aired),
        Episode(101, 1, 1, aired_at=aired),
        Episode(102, 1, 2, aired_at=aired),
    )
    ctx = _tv(unit=Unit("tv", 1), episodes=episodes, wanted=frozenset({1, 101, 102}))

    assert (Reason.BEFORE_AIRED in _reasons(_judge(name, ctx))) is early


def test_a_very_small_copy_never_replaces_a_file_whose_title_reads_as_a_language() -> None:
    # As such a file reads in a home that names no language.
    there = {102: Standing(q.HDTV_720P, sound=2, language_open=True)}
    copy = "Example.Show.S01E02.1080p.WEB-DL-GRP"

    assert not _sized(copy, 300, standings=there).accepted
    assert _sized(copy, 2000, standings=there).accepted


_ANY = QualityProfile(
    kind="tv", min_quality=q.SDTV, max_quality=q.BLURAY_1080P, cutoff=q.BLURAY_1080P
)
_BARE = "Example.Show.S01E02-GRP"


def _old(days: int = 60, **changes) -> TitleContext:
    """A home that says "Any", and an episode that aired *days* before it is judged."""
    fields = {
        "profile": _ANY,
        "merged": _ANY,
        "runtime_minutes": 40,
        "read_at": POSTED,
        "episodes": (Episode(102, 1, 2, aired_at=POSTED - timedelta(days=days)),),
    }
    return _tv(**{**fields, **changes})


@pytest.mark.parametrize(
    ("name", "mb", "changes", "reason"),
    [
        (_BARE, 400, {}, None),
        (_BARE, 400, {"days": 30}, None),
        (_BARE, 400, {"days": 29}, Reason.UNKNOWN_PICTURE),
        (_BARE, 400, {"read_at": None}, Reason.UNKNOWN_PICTURE),
        (_BARE, 400, {"profile": TV_PROFILE, "merged": TV_PROFILE}, Reason.UNKNOWN_PICTURE),
        (_BARE, 100, {}, Reason.TOO_SMALL),
        (_BARE, 6100, {}, Reason.SIZE),
        (_BARE, 400, {"runtime_minutes": None}, Reason.UNKNOWN_PICTURE),
        ("Example.Show.S01E02.PreDVD-GRP", 400, {}, Reason.CINEMA_RECORDING),
        ("Example.Show.S01E02.TS-GRP", 400, {}, Reason.CINEMA_RECORDING),
        ("Example.Show.S01E02.HQCAM-GRP", 400, {}, Reason.CINEMA_RECORDING),
    ],
)
def test_a_name_that_states_no_quality_is_taken_only_as_a_home_saying_any_can_trust_it(
    name, mb, changes, reason
) -> None:
    ctx = _old(**changes)
    verdict = _judge(name, ctx, size=mb * MB)

    assert _reasons(verdict) == ({reason} if reason else set())
    picked = replace(ctx, chosen=frozenset({(3, "guid-1")}))
    if reason and ctx.merged is _ANY:
        assert _judge(name, picked, size=mb * MB).accepted


@pytest.mark.parametrize(
    ("home_at", "out_at", "taken"),
    [(60, 60, True), (None, 60, True), (None, 20, False), (None, None, False)],
)
def test_a_film_of_no_stated_quality_waits_until_it_is_long_out(home_at, out_at, taken) -> None:
    profile = QualityProfile(
        kind="movie", min_quality=q.WORKPRINT, max_quality=q.REMUX_2160P, cutoff=q.BLURAY_1080P
    )
    ago = {days: POSTED - timedelta(days=days) for days in (20, 60)}
    ctx = _movie(
        profile=profile, merged=profile, runtime_minutes=100, read_at=POSTED,
        home_at=ago.get(home_at), out_at=ago.get(out_at),
    )  # fmt: skip

    assert _judge("The.Lord.of.Things.2014-GRP", ctx, size=900 * MB).accepted is taken


def test_a_name_of_no_stated_quality_is_left_to_a_search() -> None:
    ctx = _old()
    assert a_surer_may_come(_judge(_BARE, ctx, size=400 * MB).candidate, ctx)
    assert not a_surer_may_come(_judge(EPISODE, ctx).candidate, ctx)


def test_a_copy_the_import_would_turn_away_for_its_titles_language_is_not_fetched() -> None:
    show = Show("Example Show", 2001, episodes={(1, 2): Told("Learning German", None, None)})
    ctx = _tv(show=show, standings={102: Standing(q.HDTV_720P)}, original_language="en")

    verdict = _judge("Example.Show.S01E02.Learning.German.1080p.WEB-DL-GRP", ctx)

    assert _reasons(verdict) == {Reason.NOT_AN_UPGRADE}


def test_a_home_date_far_behind_the_films_year_is_a_reissue_and_holds_nothing_back() -> None:
    name = "The.Lord.of.Things.2014.1080p.BluRay.x264-GRP"
    ctx = _movie(home_at=POSTED + timedelta(days=40), read_at=POSTED)

    assert Reason.BEFORE_HOME not in _reasons(_judge(name, ctx))


@pytest.mark.parametrize(("home_after", "early"), [(-5, False), (10, True)])
def test_an_unnamed_copy_posted_before_the_film_was_at_home_is_likely_a_cinema_one(
    home_after, early
) -> None:
    profile = MOVIE_PROFILE.merged({"min_quality": q.WORKPRINT, "cutoff": q.BLURAY_1080P})
    home_at = POSTED + timedelta(days=home_after)
    ctx = _movie(
        profile=profile, merged=profile, runtime_minutes=100, home_at=home_at, out_at=home_at,
        read_at=POSTED + timedelta(days=90), year=None,
    )  # fmt: skip

    reasons = _reasons(_judge("The.Lord.of.Things.2014-GRP", ctx, size=900 * MB))

    assert reasons == ({Reason.CINEMA_RECORDING} if early else set())


@pytest.mark.parametrize(
    ("tags", "hinted"),
    [
        ("CINEMA", True),
        ("C1NEMA.LINE", True),
        ("TS", True),
        ("PreDVD.XviD", True),
        ("TS.XviD", True),
        ("Cam.Trouble", False),
        ("The.Cam", False),
        ("TS.Eliot.Night", False),
        ("The.Old.Cinema", False),
        ("HC.Andersen", False),
    ],
)
def test_a_cinema_word_in_an_unnamed_episodes_own_title_hints_at_nothing(tags, hinted) -> None:
    verdict = _judge(f"Example.Show.S01E02.{tags}-GRP", _old(), size=400 * MB)

    assert _reasons(verdict) == ({Reason.CINEMA_RECORDING} if hinted else set())


def test_an_unnamed_film_of_no_date_is_not_called_too_new() -> None:
    profile = MOVIE_PROFILE.merged({"min_quality": q.WORKPRINT, "cutoff": q.BLURAY_1080P})
    ctx = _movie(profile=profile, merged=profile, runtime_minutes=100, read_at=POSTED)

    ((rejection,),) = [_judge("The.Lord.of.Things.2014-GRP", ctx, size=900 * MB).rejections]

    assert "not known" in rejection.text and "too new" not in rejection.text


@pytest.mark.parametrize("ending", ["-HC", "-TS"])
def test_a_cinema_word_where_a_group_stands_still_hints_in_an_unnamed_copy(ending) -> None:
    verdict = _judge(f"Example.Show.S01E02{ending}", _old(), size=400 * MB)

    assert _reasons(verdict) == {Reason.CINEMA_RECORDING}


def test_a_pack_is_held_to_the_air_date_of_its_last_episode() -> None:
    episodes = (
        Episode(101, 1, 1, aired_at=POSTED - timedelta(days=900)),
        Episode(201, 2, 1, aired_at=POSTED + timedelta(days=400)),
    )
    ctx = _tv(unit=Unit("tv", 1), episodes=episodes, wanted=frozenset({101, 201}))

    assert Reason.BEFORE_AIRED in _reasons(_judge("Example.Show.S01-S02.1080p.WEB-DL-GRP", ctx))


@pytest.mark.parametrize(
    ("name", "refused"),
    [
        ("Example.Show.S01.GERMAN.1080p.WEB-DL-GRP", True),
        ("Example.Show.S01E02.Learning.German.1080p.WEB-DL-GRP", False),
    ],
)
def test_an_episodes_title_speaks_for_no_packs_language(name, refused) -> None:
    show = Show("Example Show", 2001, episodes={(1, 2): Told("Learning German", None, None)})
    ctx = _tv(show=show, original_language="en")

    assert (Reason.LANGUAGE in _reasons(_judge(name, ctx))) is refused
