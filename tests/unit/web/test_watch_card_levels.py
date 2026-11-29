"""A card's levels of rating, opened from its thumb: where watch/card-tools.js places them on the
screen, and what their stylesheet holds for them to be pressed and to come and go."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

from tests.unit.web._css import px, style, token

HARNESS = Path(__file__).parent / "js" / "card_tools_place_harness.js"
CARDS = "_watch_cards.css"
FINGER = "(hover: none), (pointer: coarse)"
STILL = "(prefers-reduced-motion: reduce)"


def _placed() -> dict:
    result = subprocess.run(["node", str(HARNESS)], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_the_levels_rise_from_their_thumb_in_the_top_layer_and_grow_from_its_middle() -> None:
    out = _placed()["middle"]
    assert out["topLayer"]
    # 6px over the thumb (top 374), their right edge on its own (311).
    assert out["at"] == {"top": 374 - 6 - 186, "left": 311 - 54}
    assert out["from"] == ["39px", "206px"]


def test_the_levels_drop_below_a_thumb_with_too_little_room_above_it() -> None:
    # The thumb's top is 154: under the 47px kept clear at the top, 186px do not fit over it.
    out = _placed()["nearTop"]
    assert out["at"]["top"] == 154 + 28 + 6
    assert out["from"][1] == "-20px"


def test_the_levels_stay_clear_of_the_screen_s_edges_when_their_thumb_is_cut_by_one() -> None:
    out = _placed()
    assert out["offLeft"]["at"]["left"] == 8
    assert out["offRight"]["at"]["left"] == 390 - 8 - 54


def test_the_levels_follow_their_thumb_when_the_page_or_its_row_scrolls() -> None:
    assert _placed()["scrolled"]["at"] == {"top": 474 - 6 - 186, "left": 211 - 54}


def test_the_levels_close_when_their_thumb_scrolls_out_of_sight_and_follow_it_in_sight() -> None:
    out = _placed()
    assert out["scrolled"]["shut"] is False
    assert out["scrolledAway"]["shut"] and out["scrolledBelow"]["shut"]


def test_the_levels_keep_their_gap_once_the_card_s_hover_lift_settles() -> None:
    out = _placed()["settled"]
    assert out["at"]["top"] == 371 - 6 - 186


def test_a_row_keeps_no_lifted_mark_when_the_open_card_is_removed_from_it() -> None:
    out = _placed()["removed"]
    assert out["shut"] and not out["rowLifted"]


def test_without_the_top_layer_the_levels_keep_their_place_in_the_card() -> None:
    out = _placed()["noTopLayer"]
    assert not out["topLayer"] and out["at"] is None


def test_in_the_top_layer_the_levels_shed_a_popover_s_own_box_and_keep_off_the_edges() -> None:
    top = style(".rate--lift[popover]", CARDS)
    assert (top["position"], top["margin"], top["padding"], top["overflow"]) == (
        "fixed",
        "0",
        "0",
        "visible",
    )
    assert top["background"] == "none" and top["border"] == "0"
    edges = re.findall(r"max\((\d+)px, env\(safe-area-inset-(\w+), 0px\)\)", top["scroll-margin"])
    assert [side for _, side in edges] == ["top", "right", "bottom", "left"]
    assert all(int(margin) >= 8 for margin, _ in edges)


def test_every_level_is_a_finger_s_44px_wide_and_tall() -> None:
    levels = style(".rate--lift", CARDS)
    ring = style(".rate--lift .rate__set", CARDS)
    inside = 2 * px(ring["padding"]) + 2  # and its 1px border
    assert px(levels["width"]) - inside >= 44
    tall = re.search(r"min\((\d+)px", levels["height"])
    by_finger = re.search(r"max\((\d+)px", style(".card-over > .rate--lift", CARDS, FINGER)["--h"])
    assert tall and by_finger
    for height in (int(tall[1]), int(by_finger[1])):
        assert (height - inside) / 4 >= 44, height


def test_the_levels_grow_from_their_thumb_and_go_back_quicker_than_they_came() -> None:
    shut = style(".rate--lift .rate__set", CARDS)
    opened = style(".rate--lift.is-open .rate__set", CARDS)
    assert re.fullmatch(r"scale\(0?\.\d+\)", shut["transform"])
    assert (
        shut["transform-origin"].startswith("var(--ox") and "var(--oy" in shut["transform-origin"]
    )
    assert (shut["opacity"], opened["opacity"], opened["transform"]) == ("0", "1", "none")

    def took(transition: str, prop: str) -> float:
        name = re.search(rf"{prop} var\((--[\w-]+)\)", transition)
        assert name, transition
        return float(token(name[1]).rstrip("s"))

    assert took(shut["transition"], "transform") < took(opened["transition"], "transform")
    assert "var(--ease-" in opened["transition"] and "var(--ease-exit)" in shut["transition"]


def test_where_motion_is_unwanted_the_levels_only_fade() -> None:
    still = style(".rate--lift .rate__set", CARDS, STILL)
    assert still["transform"] == "none" and still["opacity"] == "1"
    whole = style(".rate--lift", CARDS, STILL)
    assert whole["opacity"] == "0"
    assert re.fullmatch(r"opacity var\(--dur-fast\) linear !important", whole["transition"])
    assert style(".rate--lift.is-open", CARDS, STILL)["opacity"] == "1"
