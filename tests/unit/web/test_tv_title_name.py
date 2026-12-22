"""The size of a title's name on the TV (static/js/tv/title.js): a long name is drawn at the
smaller size, the same while the title is asked for, once it is in and where it cannot be read."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.helpers.node_batch import run_node

HARNESS = Path(__file__).parent / "js" / "tv_title_name_harness.js"


def _name(title: str, *more: str) -> dict:
    result = run_node(HARNESS, title, *more, node_args=("--expose-internals",), timeout=60)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.mark.parametrize(
    ("title", "small"),
    [
        ("Dune: Part Two", False),
        ("The Shawshank Redemption", False),
        ("Thirty letters and no more yet", False),
        ("Everything Everywhere All at Once", True),
    ],
)
def test_a_name_that_would_wrap_at_the_big_size_is_drawn_smaller(title: str, small: bool) -> None:
    name = _name(title)
    assert name["name"] == title
    assert ("is-long" in name["className"].split()) is small


@pytest.mark.parametrize(
    ("title", "more", "small"),
    [
        ("Dune: Part Two", (), False),
        ("Everything Everywhere All at Once", (), True),
    ],
)
def test_the_waiting_page_draws_the_name_at_the_size_the_loaded_page_will(
    title: str, more: tuple[str, ...], small: bool
) -> None:
    name = _name(title, "waiting", *more)
    assert name["name"] == title
    assert ("is-long" in name["className"].split()) is small


@pytest.mark.parametrize(
    ("title", "more", "small"),
    [
        ("Dune: Part Two", (), False),
        ("Everything Everywhere All at Once", (), True),
    ],
)
def test_the_failure_page_draws_the_name_at_the_size_the_waiting_page_did(
    title: str, more: tuple[str, ...], small: bool
) -> None:
    name = _name(title, "failing", *more)
    assert name["name"] == title
    assert ("is-long" in name["className"].split()) is small


@pytest.mark.parametrize(
    ("more", "rises"), [(("waiting",), True), ((), False), (("failing",), False)]
)
def test_only_the_first_head_of_an_open_rises(more: tuple[str, ...], rises: bool) -> None:
    head = _name("Dune: Part Two", *more)["head"].split()
    assert ("is-set" not in head) is rises
