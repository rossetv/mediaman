"""Decision table for replacing an existing file."""

from __future__ import annotations

import pytest

from mediaman.domain.engine.release import quality as q
from mediaman.domain.engine.release.profile import QualityProfile
from mediaman.domain.engine.release.upgrade import Standing, is_upgrade

V1, V2, V3, REAL = q.Revision(0, 1), q.Revision(0, 2), q.Revision(0, 3), q.Revision(1, 1)


def _profile(**kw: object) -> QualityProfile:
    base: dict[str, object] = {
        "kind": "tv",
        "min_quality": q.SDTV,
        "max_quality": q.REMUX_2160P,
        "cutoff": q.BLURAY_1080P,
    }
    return QualityProfile(**(base | kw))  # type: ignore[arg-type]


def _s(
    quality: q.Quality,
    revision: q.Revision = V1,
    score: int = 0,
    group: str | None = None,
    sound: int = 1,
    unknown_gives_way: bool = False,
) -> Standing:
    return Standing(
        quality, revision, score, group, sound=sound, unknown_gives_way=unknown_gives_way
    )


def test_no_current_file_takes_the_candidate() -> None:
    assert is_upgrade(_profile(), None, _s(q.SDTV))
    assert is_upgrade(_profile(upgrades_allowed=False), None, _s(q.SDTV))


@pytest.mark.parametrize(
    ("current", "candidate", "expected"),
    [
        # below the cutoff: only a better tier
        (_s(q.HDTV_720P), _s(q.WEBDL_1080P), True),
        (_s(q.WEBDL_1080P), _s(q.HDTV_720P), False),
        (_s(q.WEBDL_720P), _s(q.WEBRIP_720P), False),  # one tier
        (_s(q.WEBDL_720P), _s(q.BLURAY_720P), True),
        # a candidate above the cutoff is fine while the file is below it
        (_s(q.WEBDL_720P), _s(q.REMUX_2160P), True),
        # at or above the cutoff: nothing is wanted
        (_s(q.BLURAY_1080P), _s(q.REMUX_2160P), False),
        (_s(q.BLURAY_1080P), _s(q.BLURAY_1080P, V2), True),
        (_s(q.BLURAY_1080P), _s(q.BLURAY_1080P, score=100), False),
        (_s(q.REMUX_1080P), _s(q.REMUX_2160P), False),
        # unknown or off-ladder current counts as at the cutoff
        (_s(q.UNKNOWN), _s(q.REMUX_2160P), False),
        # One taken knowing its quality was not stated gives way to any that states one, once.
        (_s(q.UNKNOWN, unknown_gives_way=True), _s(q.HDTV_720P), True),
        (_s(q.UNKNOWN, unknown_gives_way=True), _s(q.UNKNOWN, q.Revision(version=2)), False),
        (_s(q.HDTV_720P, unknown_gives_way=True), _s(q.UNKNOWN), False),
        (_s(q.RAWHD), _s(q.WEBDL_1080P), False),
        # revisions at equal quality
        (_s(q.WEBDL_720P), _s(q.WEBRIP_720P, V2), True),
        (_s(q.WEBDL_720P, V2), _s(q.WEBDL_720P, V3), True),
        (_s(q.WEBDL_720P, V2), _s(q.WEBDL_720P, V1), False),
        (_s(q.WEBDL_720P, V3), _s(q.WEBDL_720P, REAL), True),
        (_s(q.WEBDL_720P, REAL), _s(q.WEBDL_720P, V3), False),
        # a lower revision never wins on score
        (_s(q.WEBDL_720P, V2, 0), _s(q.WEBDL_720P, V1, 150, sound=0), False),
        # language only at equal quality and revision
        (_s(q.WEBDL_720P, V1, 0), _s(q.WEBDL_720P, V1, 100, sound=0), True),
        # a higher score that suits the home no better is no reason to swap
        (_s(q.WEBDL_720P, V1, 0), _s(q.WEBDL_720P, V1, 100), False),
        # nor is a better rank alone, but for a foreign file where no language is named
        (_s(q.WEBDL_720P, sound=2, score=-100), _s(q.WEBDL_720P, score=-100), False),
        (_s(q.WEBDL_720P), _s(q.WEBDL_720P, sound=0), False),
        (_s(q.WEBDL_720P, sound=2), _s(q.WEBDL_720P, sound=0), True),
        (_s(q.WEBDL_720P), _s(q.WEBDL_1080P, sound=2), False),
        (_s(q.WEBDL_720P, V1, 100), _s(q.WEBDL_720P, V1, 100), False),
        (_s(q.WEBDL_720P, V1, 100), _s(q.WEBDL_720P, V1, 50), False),
        # a worse tier never wins on language
        (_s(q.WEBDL_1080P, V1, -100), _s(q.WEBDL_720P, V1, 150, sound=0), False),
        # a better tier wins even with a worse score
        (_s(q.WEBDL_720P, V1, 50), _s(q.WEBDL_1080P, V1, -100), True),
        # but never at the price of the preferred language, which 100 and over stand for
        (_s(q.WEBDL_720P, V1, 100), _s(q.WEBDL_1080P, V1, -100), False),
        (_s(q.WEBDL_720P, V1, 150), _s(q.WEBDL_1080P, V1, 50), False),
        (_s(q.WEBDL_720P, V1, 100), _s(q.WEBDL_1080P, V1, 0), False),
        (_s(q.WEBDL_720P, V1, 150), _s(q.WEBDL_1080P, V1, 100), True),
    ],
)
def test_upgrade_table(current: Standing, candidate: Standing, expected: bool) -> None:
    assert is_upgrade(_profile(), current, candidate) is expected


def test_upgrades_off_still_lifts_a_file_below_the_minimum() -> None:
    p = _profile(upgrades_allowed=False, min_quality=q.WEBDL_720P)
    assert is_upgrade(p, _s(q.SDTV), _s(q.WEBDL_720P))
    assert is_upgrade(p, _s(q.SDTV), _s(q.REMUX_2160P))
    assert not is_upgrade(p, _s(q.WEBDL_720P), _s(q.WEBDL_1080P))
    assert not is_upgrade(p, _s(q.WEBDL_720P), _s(q.WEBDL_720P, score=100))


def test_upgrades_off_still_takes_a_higher_revision() -> None:
    p = _profile(upgrades_allowed=False)
    assert is_upgrade(p, _s(q.WEBDL_720P), _s(q.WEBDL_720P, V2))
    assert not is_upgrade(
        _profile(upgrades_allowed=False, upgrade_revisions=False),
        _s(q.WEBDL_720P),
        _s(q.WEBDL_720P, V2),
    )


def test_higher_revision_replaces_a_file_at_or_above_the_cutoff() -> None:
    assert is_upgrade(_profile(), _s(q.BLURAY_1080P), _s(q.BLURAY_1080P, V2))
    assert is_upgrade(_profile(), _s(q.REMUX_2160P), _s(q.REMUX_2160P, V2))
    assert not is_upgrade(
        _profile(upgrade_revisions=False), _s(q.BLURAY_1080P), _s(q.BLURAY_1080P, V2)
    )


def test_a_proper_of_another_quality_does_not_replace_a_file_at_the_cutoff() -> None:
    # a WEB-DL proper is no reason to swap a WEBRip file that already meets the cutoff
    p = _profile(cutoff=q.WEBDL_1080P)
    assert not is_upgrade(p, _s(q.WEBRIP_1080P), _s(q.WEBDL_1080P, V2))
    assert is_upgrade(p, _s(q.WEBRIP_1080P), _s(q.WEBRIP_1080P, V2))
    off = _profile(upgrades_allowed=False, min_quality=q.WEBDL_1080P)
    assert not is_upgrade(off, _s(q.WEBRIP_1080P), _s(q.WEBDL_1080P, V2))
    # below the cutoff the other quality of the same tier may still take a proper
    below = _profile(cutoff=q.BLURAY_1080P)
    assert is_upgrade(below, _s(q.WEBRIP_1080P), _s(q.WEBDL_1080P, V2))


def test_a_language_score_below_zero_is_replaced_at_the_cutoff() -> None:
    cur = _s(q.BLURAY_2160P, score=-100)
    p = _profile(cutoff=q.BLURAY_2160P)
    assert is_upgrade(p, cur, _s(q.BLURAY_2160P, score=0, sound=0))
    assert not is_upgrade(p, cur, _s(q.BLURAY_2160P, score=-100))
    assert not is_upgrade(p, _s(q.BLURAY_2160P, score=0), _s(q.BLURAY_2160P, score=150, sound=0))
    # a worse revision never wins on score, and upgrades off keeps the file
    assert not is_upgrade(p, _s(q.BLURAY_2160P, V2, -100), _s(q.BLURAY_2160P, V1, 0, sound=0))
    assert not is_upgrade(
        _profile(cutoff=q.BLURAY_2160P, upgrades_allowed=False),
        cur,
        _s(q.BLURAY_2160P, score=0, sound=0),
    )


def test_revisions_can_be_turned_off_without_blocking_other_upgrades() -> None:
    p = _profile(upgrade_revisions=False)
    assert not is_upgrade(p, _s(q.WEBDL_720P), _s(q.WEBDL_720P, V2))
    assert is_upgrade(p, _s(q.WEBDL_720P), _s(q.WEBDL_1080P))
    assert is_upgrade(p, _s(q.WEBDL_720P), _s(q.WEBDL_720P, score=100, sound=0))


@pytest.mark.parametrize(
    ("current_group", "candidate_group", "expected"),
    [
        ("GrpA", "GrpA", True),
        ("GrpA", "grpa", True),
        ("GrpA", "GrpB", False),
        (None, "GrpA", False),
        ("GrpA", None, False),
        (None, None, False),
    ],
)
def test_anime_revision_only_from_the_same_group(
    current_group: str | None, candidate_group: str | None, expected: bool
) -> None:
    cur = _s(q.WEBDL_720P, V1, group=current_group)
    new = _s(q.WEBDL_720P, V2, group=candidate_group)
    assert is_upgrade(_profile(), cur, new, series_type="anime") is expected


def test_standard_series_proper_ignores_the_group() -> None:
    cur = _s(q.WEBDL_720P, V1, group="GrpA")
    assert is_upgrade(_profile(), cur, _s(q.WEBDL_720P, V2, group="GrpB"))


REPACK = q.Revision(0, 2, is_repack=True)


@pytest.mark.parametrize("series_type", ["standard", "anime", "daily"])
@pytest.mark.parametrize(
    ("current_group", "candidate_group", "expected"),
    [("GrpA", "grpa", True), ("GrpA", "GrpB", False), (None, "GrpA", False), ("GrpA", None, False)],
)
def test_repack_only_from_the_same_group(
    series_type: str, current_group: str | None, candidate_group: str | None, expected: bool
) -> None:
    cur = _s(q.WEBDL_720P, V1, group=current_group)
    new = _s(q.WEBDL_720P, REPACK, group=candidate_group)
    assert is_upgrade(_profile(), cur, new, series_type=series_type) is expected


def test_anime_other_group_may_still_upgrade_quality_or_score() -> None:
    cur = _s(q.WEBDL_720P, group="GrpA")
    assert is_upgrade(_profile(), cur, _s(q.WEBDL_1080P, group="GrpB"), series_type="anime")
    assert is_upgrade(
        _profile(), cur, _s(q.WEBDL_720P, score=100, group="GrpB", sound=0), series_type="anime"
    )


def test_movie_ladder_uses_its_own_order() -> None:
    p = QualityProfile("movie", q.DVD, q.REMUX_2160P, q.BLURAY_2160P)
    assert is_upgrade(
        p, _s(q.HDTV_1080P), _s(q.WEBDL_1080P)
    )  # 1080 web outranks 1080 hdtv for movies
    assert not is_upgrade(p, _s(q.BLURAY_2160P), _s(q.REMUX_2160P))


@pytest.mark.parametrize(
    ("candidate", "expected"),
    [(q.DVD, False), (q.BLURAY_576P, False), (q.HDTV_720P, True), (q.WEBDL_1080P, True)],
)
def test_only_a_copy_of_720p_or_more_replaces_a_file_of_unnamed_quality(candidate, expected):
    profile = _profile(min_quality=q.SDTV)
    current = _s(q.UNKNOWN, unknown_gives_way=True)

    assert is_upgrade(profile, current, _s(candidate)) is expected
