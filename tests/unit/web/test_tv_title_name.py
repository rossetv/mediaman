"""The size of a title's name on the TV (static/js/tv/title.js): a name long enough to wrap at the
big size is drawn at the smaller one, so that two lines of it, a note and the cast row still end
above the screen's safe margin."""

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
        ("Gypsy Pygmy Jumping Quickly", True),
        ("Everything Everywhere All at Once", True),
    ],
)
def test_a_name_that_would_wrap_at_the_big_size_is_drawn_smaller(title: str, small: bool) -> None:
    name = _name(title)
    assert name["name"] == title
    assert ("is-long" in name["className"].split()) is small


def test_a_short_name_of_wide_letters_that_wraps_at_the_big_size_is_drawn_smaller() -> None:
    name = _name("劇場版 呪術廻戦 0 東京都立呪術高等専門学校", "wraps")
    assert "is-long" in name["className"].split()


@pytest.mark.parametrize(
    ("title", "more", "small"),
    [
        ("Dune: Part Two", (), False),
        ("The Gypsy Pygmy Jumping Quickly", (), True),
        ("劇場版 呪術廻戦 0 東京都立呪術高等専門学校", ("wraps",), True),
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
        ("The Gypsy Pygmy Jumping Quickly", (), True),
        ("劇場版 呪術廻戦 0 東京都立呪術高等専門学校", ("wraps",), True),
    ],
)
def test_the_failure_page_draws_the_name_at_the_size_the_waiting_page_did(
    title: str, more: tuple[str, ...], small: bool
) -> None:
    name = _name(title, "failing", *more)
    assert name["name"] == title
    assert ("is-long" in name["className"].split()) is small


@pytest.mark.parametrize(("kind", "kick"), [("movie", "Film"), ("show", "Show"), ("", "\u00a0")])
def test_the_waiting_page_holds_the_kicker_line_above_the_name(kind: str, kick: str) -> None:
    name = _name("Dune: Part Two", "waiting", f"kind={kind}")
    assert name["kickBeforeName"] is True
    assert name["kick"] == kick


@pytest.mark.parametrize(("kind", "kick"), [("movie", "Film"), ("show", "Show"), ("", "\u00a0")])
def test_the_failure_page_holds_the_kicker_line_above_the_name(kind: str, kick: str) -> None:
    name = _name("Dune: Part Two", "failing", f"kind={kind}")
    assert name["kickBeforeName"] is True
    assert name["kick"] == kick


@pytest.mark.parametrize(
    ("more", "rises"), [(("waiting",), True), ((), False), (("failing",), False)]
)
def test_only_the_first_head_of_an_open_rises(more: tuple[str, ...], rises: bool) -> None:
    head = _name("Dune: Part Two", *more)["head"].split()
    assert ("is-set" not in head) is rises
