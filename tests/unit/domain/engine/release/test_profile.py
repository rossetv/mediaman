"""Profile acceptance, scoring and per-title override."""

from __future__ import annotations

import pytest

from mediaman.domain.engine.release import quality as q
from mediaman.domain.engine.release.parsed import parse_release
from mediaman.domain.engine.release.profile import QualityProfile, validate_override


def _tv(**kw: object) -> QualityProfile:
    base: dict[str, object] = {
        "kind": "tv",
        "min_quality": q.SDTV,
        "max_quality": q.BLURAY_2160P,
        "cutoff": q.BLURAY_1080P,
    }
    return QualityProfile(**(base | kw))  # type: ignore[arg-type]


def _reject(
    p: QualityProfile,
    name: str = "Some.Show.S01E01",
    quality: q.Quality = q.WEBDL_1080P,
    **kw: object,
) -> str | None:
    args: dict[str, object] = {"languages": ["unknown"], "dolby_vision": False} | kw
    return p.rejection(name, quality, **args)  # type: ignore[arg-type]


def test_range_is_inclusive_and_webrip_shares_webdl_tier() -> None:
    p = _tv(min_quality=q.WEBDL_720P, max_quality=q.WEBDL_1080P, cutoff=q.WEBDL_1080P)
    assert p.allows(q.WEBRIP_720P) and p.allows(q.BLURAY_720P) and p.allows(q.WEBRIP_1080P)
    assert not p.allows(q.HDTV_720P) and not p.allows(q.BLURAY_1080P)


def test_always_rejected_and_out_of_range() -> None:
    p = _tv()
    assert "never taken" in (_reject(p, quality=q.RAWHD) or "")
    assert "never taken" in (_reject(p, quality=q.BRDISK) or "")
    assert _reject(p, quality=q.REMUX_2160P) is not None
    assert _reject(p, quality=q.WEBDL_1080P) is None


@pytest.mark.parametrize(
    ("kw", "message"),
    [
        ({"min_quality": q.BLURAY_1080P, "cutoff": q.SDTV}, "min <= cutoff"),
        ({"cutoff": q.REMUX_2160P}, "min <= cutoff"),
        ({"cutoff": q.CAM}, "on the ladder"),
        ({"min_quality": q.UNKNOWN}, "Unknown"),
        ({"cutoff": q.UNKNOWN, "min_quality": q.UNKNOWN}, "Unknown"),
        ({"max_quality": q.UNKNOWN, "min_quality": q.UNKNOWN, "cutoff": q.UNKNOWN}, "Unknown"),
        ({"max_quality": q.RAWHD}, "on the ladder"),
    ],
)
def test_invalid_profiles_are_refused(kw: dict[str, object], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        _tv(**kw)


def test_dolby_vision_refused_only_when_not_allowed() -> None:
    assert _reject(_tv(dolby_vision_allowed=False), dolby_vision=True) is not None
    assert _reject(_tv(dolby_vision_allowed=False), dolby_vision=False) is None
    assert _reject(_tv(), dolby_vision=True) is None


@pytest.mark.parametrize(
    ("name", "refused"),
    [
        ("Some.Show.S01E01.1080p.HC.WEB-DL", True),
        ("Some.Show.S01E01.1080p.hc.WEB-DL", True),
        ("Some.Show.S01E01.1080p.Hardcoded.Subs", False),
        ("Some.Show.S01E01.1080p.ARCHER.WEB-DL", False),
        ("Some.Show.S01E01.1080p.WEB-DL.HC-GRP", True),
        ("Some.Show.S01E01.1080p.WEB-DL", False),
    ],
)
def test_refused_terms_are_whole_words_ignoring_case(name: str, refused: bool) -> None:
    assert (_reject(_tv(refused_terms=("HC",)), name) is not None) is refused


@pytest.mark.parametrize("tag", ["BDRemux", "BluRay.Remux"])
def test_the_refused_word_remux_refuses_a_remux_however_it_is_joined(tag: str) -> None:
    name = f"Some.Show.S01E01.1080p.{tag}.x264-GRP"
    quality = parse_release(name, "tv").quality
    refusal = _reject(_tv(refused_terms=("Remux",)), name, quality)
    assert refusal == "contains the refused term 'Remux'"
    assert _reject(_tv(), name, quality) is None


def test_any_other_refused_word_still_wants_its_edges() -> None:
    assert _reject(_tv(refused_terms=("cam",)), "Camelot.S01E01.1080p.WEB-DL") is None


def test_multi_word_term_matches_across_separators() -> None:
    p = _tv(refused_terms=("hard coded", ""))
    assert _reject(p, "Some.Show.Hard.Coded.1080p") is not None
    assert _reject(p, "Some.Show.1080p") is None


def test_language_score_and_refusal() -> None:
    p = _tv(
        preferred_language="en",
        prefer_original_language=True,
        refuse_without_preferred_language=True,
    )
    assert p.language_score(["en"], "ja") == 100
    assert p.language_score(["en", "ja"], "ja") == 150
    assert p.language_score(["fr"], "ja") == -100
    assert p.language_score(["unknown"], "en") == 150
    assert p.language_score(["unknown"], "ja") == -100 + 50
    assert p.language_score(["unknown"], None) == 0
    assert _reject(p, languages=["fr"], original_language="ja") is not None
    assert _reject(p, languages=["unknown"], original_language="ja") is not None
    assert _reject(p, languages=["unknown"], original_language="en") is None
    assert _reject(p, languages=["unknown"]) is None
    assert _reject(p, languages=["multi"], original_language="ja") is None
    assert _reject(p, languages=["en"], original_language="ja") is None


def test_no_preferred_language_never_refuses() -> None:
    assert _reject(_tv(refuse_without_preferred_language=True), languages=["fr"]) is None


def test_dolby_vision_adds_a_tie_break_only_when_allowed() -> None:
    assert _tv().ranking_score(["unknown"], True) == 1
    assert _tv(dolby_vision_allowed=False).ranking_score(["unknown"], True) == 0
    assert _tv(preferred_language="en").ranking_score(["en"], True) > _tv(
        preferred_language="en"
    ).ranking_score(["fr"], True)


def test_size_limits_need_both_size_and_runtime() -> None:
    p = _tv(min_mb_per_minute=5, max_mb_per_minute=50)
    assert _reject(p, size_mb=1200, runtime_minutes=60) is None
    assert _reject(p, size_mb=100, runtime_minutes=60) is not None
    assert _reject(p, size_mb=6000, runtime_minutes=60) is not None
    assert _reject(p, size_mb=100) is None
    assert _reject(p, size_mb=100, runtime_minutes=0) is None


def test_override_replaces_only_the_fields_it_sets() -> None:
    base = _tv(refused_terms=("hc",), dolby_vision_allowed=True)
    merged = base.merged({"dolby_vision_allowed": False, "max_quality": q.BLURAY_1080P})
    assert merged.dolby_vision_allowed is False
    assert merged.max_quality == q.BLURAY_1080P
    assert merged.cutoff == base.cutoff and merged.refused_terms == ("hc",)
    assert base.dolby_vision_allowed is True


def test_override_none_clears_only_optional_fields() -> None:
    base = _tv(preferred_language="en", min_mb_per_minute=5, max_mb_per_minute=50)
    cleared = base.merged(
        {"preferred_language": None, "min_mb_per_minute": None, "max_mb_per_minute": None}
    )
    assert cleared.preferred_language is None
    assert cleared.min_mb_per_minute is None and cleared.max_mb_per_minute is None
    with pytest.raises(ValueError, match="cutoff"):
        base.merged({"cutoff": None})


def test_override_none_on_a_required_flag_is_refused() -> None:
    # the ladder check does not see a flag, so only the clear-a-required-field guard stops this
    with pytest.raises(ValueError, match="cannot clear upgrades_allowed"):
        _tv().merged({"upgrades_allowed": None})


def test_override_refused_terms_add_to_the_library_terms() -> None:
    merged = _tv(refused_terms=("hc", "cam")).merged({"refused_terms": ("sub", "hc")})
    assert merged.refused_terms == ("hc", "cam", "sub")


def test_override_with_an_unknown_key_is_a_value_error() -> None:
    with pytest.raises(ValueError, match="colour"):
        _tv().merged({"colour": 1})


def test_override_cannot_change_the_kind() -> None:
    with pytest.raises(ValueError, match="kind"):
        _tv().merged({"kind": "movie"})


def test_override_refused_terms_as_one_string_is_refused_not_split_into_letters() -> None:
    with pytest.raises(ValueError, match="refused_terms"):
        _tv(refused_terms=("hc",)).merged({"refused_terms": "sub"})


def test_override_that_breaks_the_ladder_is_refused() -> None:
    with pytest.raises(ValueError, match="override"):
        _tv().merged({"max_quality": q.SDTV})


def test_validate_override_accepts_a_good_one_and_refuses_a_bad_one() -> None:
    validate_override(_tv(), {"dolby_vision_allowed": False})
    with pytest.raises(ValueError):
        validate_override(_tv(), {"max_quality": q.SDTV})
    with pytest.raises(ValueError):
        validate_override(_tv(), {"nope": 1})


def test_dolby_vision_never_changes_the_language_score() -> None:
    p = _tv(preferred_language="en")
    assert p.language_score(["en"]) == 100
    assert p.ranking_score(["en"], True) == 101 and p.ranking_score(["en"], True) == 101
    assert p.ranking_score(["en"], False) == p.language_score(["en"])


def test_original_language_bonus_only_when_asked_for() -> None:
    assert _tv(prefer_original_language=False).language_score(["ja"], "ja") == 0


def test_a_missing_language_is_not_refused_when_refusal_is_off() -> None:
    p = _tv(preferred_language="en", refuse_without_preferred_language=False)
    assert _reject(p, languages=["fr"]) is None


def test_refused_term_boundaries() -> None:
    p = _tv(refused_terms=("hc",))
    for ok in ("Some.Show.Archchc.1080p", "Some.Show.ABChc", "Some.Show.hcx.1080p"):
        assert _reject(p, ok) is None, ok
    assert _reject(p, "Some.Show.x.hc.y") is not None
    assert _reject(_tv(refused_terms=("",)), "Foo..bar") is None


def test_size_limits_with_runtime_but_no_size_and_at_the_edges() -> None:
    p = _tv(min_mb_per_minute=5, max_mb_per_minute=50)
    assert _reject(p, runtime_minutes=60) is None
    assert _reject(p, size_mb=300, runtime_minutes=60) is None
    assert _reject(p, size_mb=3000, runtime_minutes=60) is None


def test_min_equal_to_cutoff_is_accepted() -> None:
    assert _tv(min_quality=q.WEBDL_1080P, cutoff=q.WEBDL_1080P).cutoff_rank > 0


def test_multi_with_no_preferred_language_scores_zero() -> None:
    assert _tv().language_score(["multi"], "ja") == 0


@pytest.mark.parametrize(
    ("languages", "original", "preferred", "score"),
    [
        (["multi", "fr"], "ja", "en", -100),
        (["multi", "fr"], "en", "en", 100),
        (["multi", "fr"], None, "en", 0),
        (["multi", "ja"], "ja", "en", 0),
        (["multi"], "ja", "en", 0),
        (["multi"], "en", "en", 100),
        (["multi"], "ja", "fr", 100),
    ],
)
def test_multi_holds_what_it_names_and_the_original(languages, original, preferred, score) -> None:
    assert _tv(preferred_language=preferred).language_score(languages, original) == score


@pytest.mark.parametrize(
    ("kw", "release", "rule"),
    [
        ({"min_quality": q.HDTV_720P}, {"quality": q.SDTV}, "lo"),
        ({}, {"quality": q.REMUX_2160P}, "hi"),
        ({}, {"quality": q.RAWHD}, "never"),
        ({"dolby_vision_allowed": False}, {"dolby_vision": True}, "dv"),
        ({"refused_terms": ("x265",)}, {"name": "Some.Show.S01E01.x265"}, "terms"),
        ({"max_mb_per_minute": 10.0}, {"size_mb": 1000.0, "runtime_minutes": 45.0}, "big"),
        ({"min_mb_per_minute": 10.0}, {"size_mb": 100.0, "runtime_minutes": 45.0}, "small"),
    ],
)
def test_a_refusal_names_the_rule_behind_it(
    kw: dict[str, object], release: dict[str, object], rule: str
) -> None:
    args: dict[str, object] = {
        "name": "Some.Show.S01E01",
        "quality": q.WEBDL_1080P,
        "languages": ["unknown"],
        "dolby_vision": False,
    } | release
    refused = _tv(**kw).refusal(**args)  # type: ignore[arg-type]
    assert refused is not None and refused[0] == rule


@pytest.mark.parametrize(
    ("original", "languages", "refused"),
    [
        ("en", ["fr"], True),
        ("en", ["en"], False),
        ("en", ["unknown"], False),
        ("en", ["multi"], False),
        ("cn", ["yue"], False),
        (None, ["fr"], False),
    ],
)
def test_only_the_original_language_refuses_other_languages(
    original: str | None, languages: list[str], refused: bool
) -> None:
    p = _tv(prefer_original_language=True, refuse_without_preferred_language=True)
    got = _reject(p, languages=languages, original_language=original)
    assert (got is not None) is refused
