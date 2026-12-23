"""Tests for the migration report."""

from __future__ import annotations

import pytest

from mediaman.domain.engine.migrate.report import common_cause


@pytest.mark.parametrize(
    ("reasons", "cause"),
    [
        (["Show 1: no TMDB id, and no TMDB key to find one by TVDB id 5"], "no_tmdb"),
        (["Show 1: no TMDB id; TMDB could not be reached for TVDB id 5"], "tmdb_away"),
        (["Show 1: no TMDB id; TMDB has no series for TVDB id 5", "Film: no TMDB id"], "match"),
        (["Show 1: no TMDB id", "Show 2: no TMDB id; TMDB could not be reached"], None),
    ],
)
def test_tmdb_that_was_not_asked_is_another_cause_than_tmdb_that_knows_no_match(reasons, cause):
    assert common_cause(reasons) == cause
