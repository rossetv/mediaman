"""Profile acceptance, scoring and per-title override."""

from __future__ import annotations

import pytest

from mediaman.domain.engine.release import quality as q
from mediaman.domain.engine.release.profile import QualityProfile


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
    assert _reject(p, quality=q.RAWHD) is not None
    assert _reject(p, quality=q.BRDISK) is not None
    assert _reject(p, quality=q.REMUX_2160P) is not None
    assert _reject(p, quality=q.WEBDL_1080P) is None


@pytest.mark.parametrize(
    ("kw", "message"),
    [
        ({"min_quality": q.BLURAY_1080P, "cutoff": q.SDTV}, "min <= cutoff"),
        ({"cutoff": q.REMUX_2160P}, "min <= cutoff"),
        ({"cutoff": q.CAM}, "on the ladder"),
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
    assert _tv().score(["unknown"], True) == 1
    assert _tv(dolby_vision_allowed=False).score(["unknown"], True) == 0
    assert _tv(preferred_language="en").score(["en"], True) > _tv(preferred_language="en").score(
        ["fr"], True
    )


def test_size_limits_need_both_size_and_runtime() -> None:
    p = _tv(min_mb_per_minute=5, max_mb_per_minute=50)
    assert _reject(p, size_mb=1200, runtime_minutes=60) is None
    assert _reject(p, size_mb=100, runtime_minutes=60) is not None
    assert _reject(p, size_mb=6000, runtime_minutes=60) is not None
    assert _reject(p, size_mb=100) is None
    assert _reject(p, size_mb=100, runtime_minutes=0) is None


def test_override_replaces_only_the_fields_it_sets() -> None:
    base = _tv(refused_terms=("hc",), dolby_vision_allowed=True)
    merged = base.merged(
        {"dolby_vision_allowed": False, "cutoff": None, "max_quality": q.BLURAY_1080P}
    )
    assert merged.dolby_vision_allowed is False
    assert merged.max_quality == q.BLURAY_1080P
    assert merged.cutoff == base.cutoff and merged.refused_terms == ("hc",)
    assert base.dolby_vision_allowed is True


def test_override_that_breaks_the_ladder_is_refused() -> None:
    with pytest.raises(ValueError):
        _tv().merged({"max_quality": q.SDTV})
