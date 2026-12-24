"""Home read again with whole rows come or gone around the focus (static/js/tv/home.js, rows.js),
under node beside the real tv.js: what is under the focus does not move, and a focus whose row went
lands on what that row's place already shows."""

from __future__ import annotations

from functools import partial
from pathlib import Path

import pytest

from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "tv_home_fresh_harness.js"


_run = partial(run_harness, HARNESS, node_args=("--expose-internals",), timeout=60)


@pytest.mark.parametrize("net", ["added", "removed"])
def test_rows_come_or_gone_above_the_focus_move_the_rows_at_once(net) -> None:
    out = _run("rowsAbove", net)
    assert out["errors"] == []
    assert (out["homes"], out["focused"]) == (2, "f3")
    assert out["moves"], "the rows were not scrolled to the focus's row anew"
    # The rows, and each row fading in or out above the focus, took their new place with no
    # transition, and had it back once they were there.
    for _, rows, sections in out["moves"]:
        assert rows == "none"
        assert set(sections) == {"none"}
    assert set(out["after"]) == {""}


@pytest.mark.parametrize(
    ("films", "focused"),
    [("left", "f6"), ("fresh", "f1"), ("paged", "f7"), ("leftPaged", "f7")],
)
def test_a_focus_whose_row_went_lands_on_what_the_row_under_it_shows(films, focused) -> None:
    out = _run("rowGone", films)
    assert out["errors"] == []
    assert (out["homes"], out["was"]) == (2, "d2")
    # Where the films row was left, or its first card that shows, not d2's place in it.
    assert out["focused"] == focused
    # Its cards stay where they were: nothing slides along the row.
    assert all(transition == "none" for _, transition in out["moves"])
    assert out["now"] == out["paged"]
