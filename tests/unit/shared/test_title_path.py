"""The readable title addresses, against the vectors the page's script shares."""

import json
from pathlib import Path

import pytest

from mediaman.shared.title_path import slugify, title_path

_VECTORS = json.loads(
    (Path(__file__).parents[2] / "fixtures" / "title_paths.json").read_text(encoding="utf-8")
)


@pytest.mark.parametrize(("text", "slug"), _VECTORS["slugs"])
def test_slug_matches_the_shared_vector(text: str, slug: str) -> None:
    assert slugify(text) == slug


@pytest.mark.parametrize("case", _VECTORS["paths"], ids=lambda c: c["path"])
def test_title_path_matches_the_shared_vector(case: dict) -> None:
    given = {k: case[k] for k in ("year", "season", "kind") if k in case}
    assert title_path(case["ref"], case["title"], **given) == case["path"]


def test_a_slug_never_ends_on_a_dash_where_it_is_cut() -> None:
    assert slugify("a" * 59 + " b") == "a" * 59


@pytest.mark.parametrize("ref", ["", "movie-", "movie-12x", "episode-5", "show-1/../x"])
def test_a_ref_that_is_no_title_leads_home(ref: str) -> None:
    assert title_path(ref, "Anything") == "/"


def test_a_film_has_no_season() -> None:
    assert title_path("movie-5", "Up", season=2) == "/movie/up-5"
