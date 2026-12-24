"""The Watch pages' leaving line, card motion and search, run under node against a fake DOM."""

from __future__ import annotations

from functools import partial
from pathlib import Path

from tests.helpers.node_batch import run_harness

HARNESS = Path(__file__).parent / "js" / "watch_harness.js"


_run = partial(run_harness, HARNESS)


def test_a_card_taken_out_closes_its_slot_while_it_fades_without_squashing_its_content() -> None:
    out = _run("cardExit")
    # The whole exit fits --dur-slow (250ms); the slot starts closing at 0.6 of it.
    assert out["duration"] == 250
    assert out["lastOpen"] == 0.6
    assert out["lastOpen"] < out["faded"] <= 1
    assert all(width == "20px" for width in out["pinned"])


def test_a_swap_stacks_both_nodes_while_they_cross_fade_then_leaves_only_the_new_one() -> None:
    out = _run("swap")
    assert out["stacked"] is True
    assert out["cell"] == ["1 / 1", "1 / 1"]
    assert sorted(out["faded"]) == [["new", 0, 1], ["old", 1, 0]]
    assert out["after"] == ["new"]
    assert out["oldGone"] is True


def test_a_drop_or_a_newer_swap_during_a_fade_wins_over_the_older_fades_end() -> None:
    out = _run("swapInterrupted")
    assert out["dropped"] == []
    for ending in (out["olderEndsFirst"], out["newerEndsFirst"]):
        assert (ending["newerCell"], ending["oneStack"]) == ("1 / 1", True)
        assert "v2" in ending["between"]
        assert (ending["after"], ending["direct"], ending["cell"]) == (["v2"], True, "")


def test_a_swap_given_the_node_fading_out_still_ends_with_only_the_newest_view() -> None:
    out = _run("swapLeaving")
    for ending in (out["oldestEndsFirst"], out["newestEndsFirst"]):
        assert ending["during"]["shown"] == ["v3"]
        assert (ending["after"], ending["direct"], ending["inert"]) == (["v3"], True, False)


def test_a_swap_with_reduced_motion_is_immediate() -> None:
    out = _run("swapReduced")
    assert out == {"after": ["new"], "animated": False}


def test_flip_slides_only_the_nodes_that_moved_from_where_they_were() -> None:
    out = _run("flip")
    assert out["moved"] == [["a", "translate(-30px, -10px)", "none"]]


def test_a_node_moved_again_on_its_way_slides_on_from_where_it_is_seen() -> None:
    assert _run("flip")["again"] == "translate(-35px, -5px)"


def test_what_has_eased_in_does_not_ease_in_again_when_a_swap_moves_it() -> None:
    assert _run("swapEased") == {"before": 2, "going": 0, "left": 0}


def test_focus_put_in_the_new_view_during_a_swap_outlives_the_fade() -> None:
    assert _run("swapFocus") == "go"


def test_a_block_that_folds_away_gives_up_all_its_room_bit_by_bit() -> None:
    start, end = _run("fold")
    assert start[1:] == [420, 24, 44, 16, 0]
    assert end == [0, 0, 0, 0, 0, 0]


def test_a_row_in_a_group_with_no_box_of_its_own_folds_the_gap_of_the_rows_with_it() -> None:
    assert _run("foldInGroup") == [["0px", "-30px"], ["-30px", "0px"]]
