"""Stored profiles read as the decision rules use them, and where a file stands against one."""

from __future__ import annotations

import json

import pytest

from mediaman.domain.engine.decide.profiles import (
    base_and_merged,
    below_cutoff,
    file_standing,
    with_overrides,
)
from mediaman.domain.engine.release import quality as q
from mediaman.domain.engine.release.profile import PREFERRED_LANGUAGE_SCORE

LIBRARY = {
    "id": 1,
    "name": "Library",
    "kind": "tv",
    "min_quality": "HDTV-720p",
    "cutoff_quality": "WEBDL-1080p",
    "max_quality": "Bluray-1080p",
    "upgrades_allowed": 1,
    "upgrade_revisions": 1,
    "dolby_vision_allowed": 1,
    "preferred_language": "en",
    "prefer_original_language": 0,
    "refuse_without_preferred": 1,
    "refused_terms": '["cam"]',
    "min_mb_per_min": 2.5,
    "max_mb_per_min": None,
}
OWN = {**LIBRARY, "id": 2, "name": "Own", "cutoff_quality": "Bluray-1080p"}


def _file(name, *, known=1, **more):
    return {
        "quality_known": known,
        "quality_name": name,
        "revision_version": 1,
        "revision_real": 0,
        "languages": "[]",
        "release_group": None,
        **more,
    }


def test_base_is_the_librarys_profile_and_merged_the_titles_own_with_overrides():
    base, merged = base_and_merged(
        LIBRARY, OWN, json.dumps({"refused_terms": ["dubbed"], "dolby_vision_allowed": False})
    )
    assert (base.cutoff, base.refused_terms, base.dolby_vision_allowed) == (
        q.WEBDL_1080P,
        ("cam",),
        True,
    )
    assert (merged.cutoff, merged.refused_terms, merged.dolby_vision_allowed) == (
        q.BLURAY_1080P,
        ("cam", "dubbed"),
        False,
    )
    assert merged.refuse_without_preferred_language and merged.min_mb_per_minute == 2.5


def test_a_title_without_its_own_profile_merges_over_the_librarys():
    base, merged = base_and_merged(LIBRARY, None, {"cutoff_quality": "HDTV-1080p"})
    assert base.cutoff == q.WEBDL_1080P and merged.cutoff == q.HDTV_1080P


def test_no_profile_on_the_title_or_its_library_gives_none():
    assert base_and_merged(None, None, None) is None


@pytest.mark.parametrize("overrides", [{"cutoff": "HDTV-1080p"}, {"max_quality": "Fancy-9000p"}])
def test_an_override_naming_no_column_or_quality_is_refused(overrides):
    base, _ = base_and_merged(LIBRARY, None, None)
    with pytest.raises(ValueError):
        with_overrides(base, overrides)


@pytest.mark.parametrize(
    ("name", "below"),
    [("HDTV-1080p", True), ("WEBRip-1080p", False), ("Bluray-1080p", False)],
)
def test_a_file_is_below_cutoff_only_under_the_cutoffs_tier(name, below):
    assert below_cutoff(_file(name), LIBRARY) is below


@pytest.mark.parametrize("file_row", [_file("HDTV-720p", known=0), _file("Fancy-9000p")])
def test_a_file_of_unknown_quality_counts_as_at_the_cutoff(file_row):
    assert below_cutoff(file_row, LIBRARY) is False


def test_with_upgrades_off_only_a_file_under_the_minimum_is_below_cutoff():
    profile = {**LIBRARY, "upgrades_allowed": 0}
    assert below_cutoff(_file("HDTV-1080p"), profile) is False
    assert below_cutoff(_file("SDTV"), profile) is True


def test_a_title_with_no_profile_or_an_unreadable_one_has_nothing_below_cutoff():
    assert below_cutoff(_file("SDTV"), None) is False
    assert below_cutoff(_file("SDTV"), {**LIBRARY, "cutoff_quality": "Fancy-9000p"}) is False


def test_a_files_standing_keeps_its_revision_group_and_language_score():
    base, _ = base_and_merged(LIBRARY, None, None)
    row = _file(
        "WEBDL-1080p", revision_version=2, revision_real=1, languages='["en"]',
        release_group="GRP", release_title="Example.Show.S01E01-GRP",
    )  # fmt: skip
    standing = file_standing(row, base)
    assert standing.quality == q.WEBDL_1080P
    assert (standing.revision.real, standing.revision.version) == (1, 2)
    assert (standing.score, standing.release_group) == (PREFERRED_LANGUAGE_SCORE, "GRP")


def test_a_profile_is_read_from_the_stored_row(conn):
    columns = [c for c in LIBRARY if c != "id"]
    conn.execute(
        f"INSERT INTO engine_quality_profiles ({', '.join(columns)})"
        f" VALUES ({', '.join('?' * len(columns))})",
        [LIBRARY[c] for c in columns],
    )
    conn.commit()
    row = conn.execute(
        "SELECT * FROM engine_quality_profiles WHERE name = ?", (LIBRARY["name"],)
    ).fetchone()
    base, merged = base_and_merged(row, None, None)
    assert base == merged
    assert (base.cutoff, base.refused_terms, base.max_mb_per_minute) == (
        q.WEBDL_1080P,
        ("cam",),
        None,
    )


@pytest.mark.parametrize(
    "rules",
    [
        {"preferred_language": "en"},
        {"preferred_language": None, "prefer_original_language": True},
    ],
    ids=["english asked for", "the original asked for"],
)
def test_a_file_stored_with_no_language_is_not_made_worse_by_a_bare_dub(rules):
    base, merged = base_and_merged(LIBRARY, None, json.dumps(rules))
    named = {"languages": '["unknown"]', "release_title": "Example.Show.S01E01.DUBBED.1080p-GRP"}
    plain = {**named, "release_title": "Example.Show.S01E01.1080p-GRP"}
    bare, untagged = (
        file_standing(_file("WEBDL-1080p", **f), merged, "ja") for f in (named, plain)
    )
    assert bare.score >= untagged.score
