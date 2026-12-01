"""The set of four thumbs a person rates a title with, run under node against a fake DOM and a
server whose answers come when the scenario says."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any

from tests.unit.web._css import token

HARNESS = Path(__file__).parent / "js" / "ratings_harness.js"
CSS = Path(__file__).resolve().parents[3] / "src/mediaman/web/static/css/_ratings.css"


def _run(scenario: str) -> Any:
    result = subprocess.run(
        ["node", str(HARNESS), scenario], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _rules() -> list[tuple[str, str, str]]:
    """The (media query, selectors, declarations) of the thumbs' stylesheet, without its frames."""
    css = re.sub(r"/\*.*?\*/", "", CSS.read_text(encoding="utf-8"), flags=re.S)
    css = re.sub(r"@keyframes [^{]+\{(?:[^{}]*\{[^{}]*\})*\s*\}", "", css)
    found = []
    for query, inside, head, body in re.findall(
        r"@media ([^{]+)\{((?:[^{}]*\{[^{}]*\})*)\s*\}|([^{}]+)\{([^{}]*)\}", css
    ):
        rules = re.findall(r"([^{}]+)\{([^{}]*)\}", inside) if query else [(head, body)]
        found += [(query, h.strip(), b) for h, b in rules]
    return found


def test_a_second_press_on_the_rating_shown_takes_it_back() -> None:
    out = _run("back")
    assert (out["first"]["on"], out["first"]["line"]) == ([], "Only you see this.")
    assert (out["before"]["on"], out["before"]["dim"]) == ([2], True)
    # At once, before the server has answered.
    assert (out["pending"]["on"], out["pending"]["dim"]) == ([], False)
    assert out["after"]["line"] == "Only you see this."
    assert out["log"] == ["GET ?refs=movie-1", "DELETE /movie-1"]
    assert [(e["phase"], e["level"], e["was"]) for e in out["events"]] == [
        ("read", 1, "unknown"),
        ("pending", None, 1),
        ("saved", None, 1),
    ]


def test_each_place_says_the_approved_words_for_each_level_and_for_none() -> None:
    said = [
        "Strong no. Gone from your picks.",
        "Not for me. Fewer like this.",
        "I like it. More like this.",
        "I love it. Counts most in your picks.",
    ]
    once = "Only you see this. You won’t be asked again."
    assert _run("levels") == {
        "plain": ["Only you see this.", *said, "Only you see this."],
        "grid": [once, *said, once],
        "lift": ["Only you see your rating.", *said, "Rating removed."],
    }


def test_a_thumb_pops_when_it_rates_and_not_when_it_is_taken_back() -> None:
    out = _run("pop")
    assert (out["on"], out["off"]) == ([False, False, False, True], [False] * 4)


def test_a_thumb_taken_back_moves_in_its_own_way() -> None:
    out = _run("pop")
    assert (out["taken"], out["again"]) == ([False, False, False, True], [False] * 4)


def test_the_highlight_slides_between_levels_and_comes_and_goes_where_there_was_none() -> None:
    assert _run("slides") == [None, "1", "3", None, None, "2", "3"]


def _reach(at: str) -> tuple[float, float, float, float]:
    """Where a hand drawn in a 24-unit square, placed *at*, can be, as it springs and tilts."""
    x, y, scale = map(
        float, re.fullmatch(r"translate\(([-\d.]+) ([-\d.]+)\) scale\(([-\d.]+)\)", at).groups()
    )
    swing = 8  # the furthest a pop or a tilt takes a hand off its place
    return x - swing, y - swing, x + 24 * scale + swing, y + 24 * scale + swing


def _holds(box: list[float], reach: tuple[float, float, float, float]) -> bool:
    x, y, width, height = box
    return x <= reach[0] and y <= reach[1] and x + width >= reach[2] and y + height >= reach[3]


def test_a_double_thumb_cuts_its_back_hand_away_with_a_mask_of_its_own() -> None:
    doubles = _run("doubles")
    assert len(doubles) == 4
    for d in doubles:
        assert d["id"] and d["backMaskedBy"] == f"url(#{d['id']})"
        assert d["cut"] == [True, "#000", "#000", "5"] and not d["frontMasked"]
    assert len({d["id"] for d in doubles}) == len(doubles)


def test_a_double_thumb_s_mask_shows_all_of_the_back_hand_but_the_front_one_s_shape() -> None:
    for d in _run("doubles"):
        reach = _reach(d["backAt"])
        assert d["rect"][4] == "#fff"
        assert _holds(d["region"], reach) and _holds(d["rect"][:4], reach), d


def test_a_double_thumb_s_back_hand_has_no_cuff_to_show_between_the_hands() -> None:
    for d in _run("doubles"):
        hands = d["backHands"]  # its outline and the fill of the person's own level alike
        assert hands and all(h.count("M") == 1 and d["frontHand"].endswith(h) for h in hands)


def _luminance(hex_colour: str) -> float:
    channels = [int(hex_colour[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    r, g, b = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def test_a_thumb_s_name_is_written_on_a_solid_fill_whatever_lies_behind_it() -> None:
    [body] = [b for m, h, b in _rules() if h == ".rate__tip" and not m]
    fill = re.search(r"background: var\((--[\w-]+)\);", body)
    words = re.search(r"(?<![-\w])color: var\((--[\w-]+)\);", body)
    assert fill and words, body
    hexes = [token(fill[1]), token(words[1])]
    light, dark = sorted((_luminance(c if len(c) == 7 else "#ffffff") for c in hexes), reverse=True)
    assert (light + 0.05) / (dark + 0.05) >= 4.5
    assert "box-shadow: 0 0 0 1px" in body  # an edge, so it reads over a dark bar too


def test_the_words_under_the_thumbs_are_at_least_three_quarters_white() -> None:
    [body] = [b for m, h, b in _rules() if h == ".rate__line" and not m]
    white = re.search(
        r"(?<![-\w])color: color-mix\(in srgb, var\(--t1\) (\d+)%, transparent\);", body
    )
    assert white and int(white[1]) >= 74, body


def test_a_thumb_answers_a_hover_only_where_a_pointer_hovers() -> None:
    hovered = [media for media, head, _ in _rules() if ":hover" in head]
    assert {m for m in hovered if "hover: hover" not in m} == {"(forced-colors: active) "}


def test_reduced_motion_leaves_the_thumbs_only_colour_and_fill() -> None:
    moves = re.compile(r"(?<![-\w])(?:animation|translate|scale|transform):(?! none)")
    moving = [(media, head) for media, head, body in _rules() if moves.search(body)]
    still = [head for media, head in moving if "no-preference" not in media]
    assert [h for h in still if ".rate__tip" not in h and ".rate__line" not in h] == []
    assert len(moving) > len(still)


def test_the_highlight_slides_off_in_the_colour_of_the_thumb_it_leaves() -> None:
    css = CSS.read_text(encoding="utf-8")
    places = [".is-down.is-double", ".is-down", ".is-up", ".is-up.is-double"]
    for place, head in enumerate(places):
        assert re.search(
            rf"\.rate__b{re.escape(head)} \{{[^}}]*--wash: var\(--wash-{place}\);", css
        )
        assert (
            f'.rate[data-from="{place}"] {{ --from: {place}; --from-wash: var(--wash-{place}); }}'
            in css
        )
    assert re.search(r"@keyframes rate-slide \{ from \{ background-color: var\(--from-wash\);", css)


def test_the_thumbs_under_a_title_take_a_phone_s_whole_width() -> None:
    plain = {h: b for m, h, b in _rules() if "599.98" in m and "--plain" in h}
    assert "width: 100%" in plain[".rate--plain"]
    assert "repeat(4, 1fr)" in plain[".rate--plain .rate__set"]
    assert "width: auto" in plain[".rate--plain .rate__b"]


def test_a_rating_that_was_not_saved_goes_back_everywhere_and_says_so() -> None:
    out = _run("fails")
    assert [s["on"] for s in out["pending"]] == [[3], [3]]
    for shown in out["failed"]:
        assert (shown["on"], shown["bad"]) == ([1], True)
        assert shown["line"] == "Your rating wasn’t saved. Try again."
    assert (out["last"]["phase"], out["last"]["level"]) == ("failed", -1)
    assert (out["again"]["on"], out["again"]["bad"]) == ([3], False)


def test_only_the_set_that_was_pressed_is_read_out() -> None:
    assert _run("fails")["live"] == ["polite", "off"]


def test_quick_presses_are_sent_one_at_a_time_and_the_last_one_wins() -> None:
    out = _run("quick")
    assert out["out1"] == ["PUT /movie-1 2"]
    assert out["out2"] == ["PUT /movie-1 2", "PUT /movie-1 -2"]
    # A failure that a later press has overtaken shows nothing.
    assert out["log"][2:] == ["PUT /movie-1 -1", "PUT /movie-1 1"]
    assert (out["look"]["on"], out["look"]["bad"]) == ([2], False)
    assert out["saved"] == [["saved", -2, None], ["saved", 1, -2]]


def test_a_double_press_ends_with_no_rating_on_the_page_and_the_server() -> None:
    out = _run("double")
    assert out["log"] == ["PUT /movie-1 2", "DELETE /movie-1"]
    assert out["look"]["on"] == []


def test_the_levels_of_a_page_are_asked_for_together_and_once() -> None:
    out = _run("batch")
    assert out["first"] == "GET ?refs=movie-0,movie-1,movie-2,show-9"
    assert out["log"][1:] == [["GET ", 100], ["GET ", 50]]
    assert out["got"] == [2, None, -2, "unknown"]


def test_a_title_that_cannot_be_rated_has_no_thumbs() -> None:
    assert _run("batch")["hidden"] is True


def test_a_title_named_another_way_elsewhere_shows_the_new_rating_too() -> None:
    out = _run("names")
    assert out["b1"] == [3]
    # Not known to be the same title: asked about again, it alone.
    assert (out["c1"], out["log"][1]) == ([3], "GET ?refs=pick-3")
    assert out["a2"] == [0]
    assert sorted(out["refs"]) == ["movie-1", "tmdb-movie-7"]


def test_a_read_from_before_a_save_does_not_undo_it() -> None:
    out = _run("late")
    assert out["order"] == ["GET ?refs=movie-1,pick-3", "PUT /movie-1 2"]
    assert (out["look"], out["b"]) == ([3], [3])
    assert out["log"][2:] == ["GET ?refs=pick-3"]


def test_a_set_mounted_after_a_failed_save_does_not_say_it_failed() -> None:
    out = _run("failedBefore")
    assert (out["later"]["line"], out["later"]["bad"]) == ("Only you see your rating.", False)
    assert out["set"]["bad"] is True
    # A refusal is the server's word that nothing changed: it is not asked again.
    assert out["log"] == []


def test_a_save_whose_answer_is_lost_is_read_again() -> None:
    out = _run("lost")
    assert out["held"]["asked"] == out["not"]["asked"] == ["GET ?refs=movie-1"]
    assert (out["not"]["look"]["on"], out["not"]["look"]["bad"]) == ([1], True)
    # Saved after all, so it no longer says it was not.
    assert (out["held"]["look"]["on"], out["held"]["look"]["bad"]) == ([3], False)


def test_the_last_known_level_is_answered_while_it_is_asked_again() -> None:
    assert _run("lost")["held"].get("meanwhile") == -1


def test_a_level_that_could_not_be_read_again_stays_known_and_is_asked_at_the_next_read() -> None:
    out = _run("offline")
    assert out.get("level") == -1
    assert (out["log"], out["then"]) == (["GET ?refs=movie-1"], 2)


def test_a_lost_answer_is_read_again_though_a_later_press_was_refused() -> None:
    assert _run("lostThenRefused") == ["GET ?refs=movie-1"]


def test_a_press_still_on_its_way_is_not_hidden_by_the_same_title_saved_elsewhere() -> None:
    assert _run("twins")["saved"] == {
        "between": [0],
        "end": [[0], [0]],
        "next": [[1], [1]],
    }


def test_a_refused_press_shows_what_the_same_title_was_saved_as_elsewhere() -> None:
    assert _run("twins")["refused"] == {
        "between": [0],
        "end": [[3], [3]],
        "next": [[1], [1]],
    }


def test_a_refused_press_is_read_again_while_the_same_title_is_being_saved_elsewhere() -> None:
    out = _run("twinsBusy")
    assert out["asked"] == ["PUT /movie-1 -1", "GET ?refs=tmdb-movie-7,movie-1"]
    assert out["end"] == [[1], [1]]


def test_a_read_that_lands_during_a_save_shows_only_if_the_save_is_refused() -> None:
    assert _run("readDuringSave") == {"during": [3], "after": [2]}


def test_a_press_before_the_read_answers_is_told_the_level_the_server_replaced() -> None:
    out = _run("unread")
    assert out["saved"][:2] == [["pending", -2, "unknown"], ["saved", -2, 2]]
    assert out["noRead"][-1] == ["saved", -2, 2]


def test_quick_presses_are_told_the_level_before_the_first_of_them() -> None:
    quick = [e for e in _run("unread")["quick"] if e[0] != "read"]
    assert quick == [
        ["pending", -2, "unknown"],
        ["pending", 1, "unknown"],
        ["pending", -2, "unknown"],
        ["pending", -1, "unknown"],
        ["saved", -1, 2],
    ]


def test_a_lost_save_read_again_is_never_told_as_the_level_before() -> None:
    out = _run("unread")
    assert [e[0] for e in out["lost"]] == ["pending", "failed", "read"]
    assert [e[2] for e in out["lost"]] == ["unknown"] * 3
    # The replaced level is the lost save's own: what was before it is not known.
    assert out["lostAgain"][-1] == ["saved", -2, "unknown"]
    assert out["lostNotHeld"][-1] == ["saved", -2, 2]


def test_a_level_known_before_a_lost_save_is_still_the_level_before_it() -> None:
    assert _run("knownLost") == [
        ["read", 1, "unknown"],
        ["pending", -2, 1],
        ["failed", 1, 1],
        ["pending", -2, 1],
        ["saved", -2, 1],
    ]


def test_a_save_after_one_that_was_lost_is_told_the_last_saved_level() -> None:
    assert _run("laterLost") == ["saved", -2, 2]


def test_a_lost_save_that_was_read_as_stored_is_the_level_before_the_next() -> None:
    assert _run("lostThenRead") == ["saved", 2, -2]


def test_an_undo_to_a_level_that_is_not_known_changes_nothing() -> None:
    assert _run("undoUnknown")["log"] == []


def test_a_set_that_is_gone_is_not_read_again_after_a_save() -> None:
    assert _run("destroyed") == ["PUT /movie-1 2"]


def test_a_page_the_browser_kept_reads_its_ratings_again() -> None:
    assert _run("kept")["on"] == [2]


def test_a_title_with_no_match_says_why_instead_of_to_try_again() -> None:
    assert _run("unmatched") == {
        "on": [],
        "dim": False,
        "line": "No match.",
        "bad": True,
        "hidden": False,
    }


def test_a_reader_gets_a_group_of_pressed_buttons_and_in_the_lift_checked_radios() -> None:
    out = _run("roles")
    assert out["plain"] == [
        *["group", "Your rating", None, "Strong no"],
        *["false", None, None, "status"],
    ]
    assert out["lift"] == [
        *["radiogroup", "Your rating", "radio", "I love it"],
        *[None, "false", "-1", "status"],
    ]


def test_what_a_page_was_drawn_with_is_known_under_every_ref_and_never_over_a_press() -> None:
    out = _run("known")
    assert out["drawn"] == [1, 1, [2], [0]]
    assert out["pending"] == [2, [3]]
    assert out["refs"] == ["movie-1", "rec-2", "tmdb-movie-7"]


def test_what_a_page_was_drawn_with_leaves_a_press_and_another_title_alone() -> None:
    out = _run("knownBusy")
    assert (out["own"], out["other"], out["joined"], out["asked"]) == (-2, [2, 1], [2, -1], 0)


def test_of_two_answers_that_differ_the_server_says_which_is_the_newer() -> None:
    out = _run("newer")
    assert out["out"] == [[1, [2]], [-1, [1]], [-1, [1]], [-1, [1]]]
    assert out["asked"] == [0, 1, 1, 0, 1]
    assert (out["pressed"], out["own"]) == (0, [2, [3]])


def test_two_refs_of_one_title_are_joined_once() -> None:
    assert sorted(_run("joinedOnce")) == ["movie-1", "tmdb-movie-7"]


def test_a_page_of_titles_is_known_without_going_through_those_known_before() -> None:
    assert _run("manyKnown") == {"told": 0, "same": [2, 2]}


def test_the_name_by_the_levels_goes_along_and_says_what_a_press_does() -> None:
    love = ["I love it", "0", 0]
    assert _run("pointed") == [
        [False, None, -1],
        ["Not for me", "2", 2],
        love,
        love,
        love,
        ["I like it", "1", 1],
        ["Take back", "0", 0],
        ["Rating removed", "0", 0],
        [False, "0", -1],
    ]


def test_a_rating_set_from_elsewhere_shows_in_the_sets_still_there() -> None:
    out = _run("set")
    assert (out["a"], out["gone"]) == ([0], [])
    assert out["log"] == ["PUT /movie-1 -2"]
    assert (out["event"]["phase"], out["event"]["level"]) == ("pending", -2)


def test_a_title_known_already_is_asked_about_again_only_when_the_reader_says_so() -> None:
    assert _run("readAgain") == {"plain": 0, "again": 1, "on": [1], "level": -1}


def test_a_rating_refused_for_too_many_says_the_server_s_words() -> None:
    assert _run("refused")["line"] == "You’ve reached today’s limit. Try again tomorrow."
