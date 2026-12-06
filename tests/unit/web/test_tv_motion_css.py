"""How the TV app's pictures, dialogs and menus move: a picture that comes in over the one it
replaces, and in and out as states that a transition turns back from where it got to."""

from __future__ import annotations

import re

import pytest

from tests.unit.web._css import medias, rules, style, text


def test_the_old_hero_picture_stays_whole_under_the_one_fading_in() -> None:
    # Two pictures fading together would dim the hero between them.
    for _, selectors, decls in rules("tv-rows.css"):
        if any(".tvh-art" in s and ".is-old" in s for s in selectors):
            assert decls.get("opacity") != "0"
    assert style(".tvh-art.is-new", "tv-rows.css")["opacity"] == "0"
    # Half-clear layers (a poster's wash) must not show the old picture through.
    assert style(".tvh-art", "tv-rows.css")["background"] == "#000"


@pytest.mark.parametrize(
    ("sheet", "layers"),
    [
        ("tv-app.css", (".tvx-dim", ".tvx-dim.is-out", ".tvx-dlg")),
        ("tv-people.css", (".tvp-menu", ".tvp-veil.is-out .tvp-menu")),
    ],
)
def test_menus_and_dialogs_go_by_transition_so_an_interrupted_exit_does_not_snap(
    sheet: str, layers: tuple[str, ...]
) -> None:
    for selector in layers:
        assert "animation" not in style(selector, sheet)
    assert not re.search(r"keyframes (tvx-gone|tvx-rise|tvp-drop|tvp-lift)", text(sheet))


def test_a_dialog_and_a_menu_leave_to_nothing_and_come_from_it() -> None:
    assert style(".tvx-dim.is-in", "tv-app.css")["opacity"] == "0"
    assert style(".tvx-dim.is-out", "tv-app.css")["opacity"] == "0"
    assert style(".tvp-veil.is-in .tvp-menu", "tv-people.css")["opacity"] == "0"
    assert style(".tvp-veil.is-out .tvp-menu", "tv-people.css")["opacity"] == "0"


def test_the_button_a_leaving_menu_was_on_is_drawn_as_the_focus_is() -> None:
    for sheet, lit in (
        ("tv-app.css", ".tvx-btn.is-kept"),
        ("tv-people.css", ".tvx .tvp-item.is-kept"),
    ):
        assert any(lit in selectors for _, selectors, _ in rules(sheet))
    kept = style(".tvx .tvp-item.is-kept", "tv-people.css")
    assert kept == style(".tvx .tvp-item.is-f", "tv-people.css")


def test_the_app_fades_in_over_the_player_and_the_connected_page() -> None:
    assert "tvx-fade" in style(".tva.on", "tv-app.css")["animation"]


def test_the_pairing_codes_words_go_before_the_next_page_shows_its_own() -> None:
    assert style("#o .code", "tv.css")["animation-duration"] == ".12s"


def test_the_screen_under_the_app_fades_out_fast_as_the_app_fades_in() -> None:
    # Fully there under the app as it comes, its words would show through the app's own.
    rule = next(d for _, sels, d in rules("tv-app.css") if "html.is-app #s" in sels)
    assert rule["visibility"] == "hidden" and rule["opacity"] == "0"
    assert rule["transition"] == "opacity .06s linear, visibility 0s .25s"


def test_the_app_fades_out_as_the_player_comes() -> None:
    assert "tva-out .15s" in style(".tva.is-gone", "tv-app.css")["animation"]
    assert re.search(
        r"@keyframes tva-out \{ from \{ visibility: visible; opacity: 1; \}", text("tv-app.css")
    )


# ── one who says they watch what plays too ──

_REDUCED = "(prefers-reduced-motion: reduce)"
_JOIN_FRAMES = ("tvp-land", "tvp-ring", "tvp-say", "tvp-more", "tvp-glint")


def _seconds(value: str) -> float:
    return float(value.rstrip("s"))


def _moves(transition: str) -> dict[str, float]:
    """What a transition moves, and for how long each."""
    parts = re.sub(r"cubic-bezier\([^)]*\)", "", transition).split(",")
    return {part.split()[0]: _seconds(part.split()[1]) for part in parts}


def test_the_joining_toast_springs_into_place_and_leaves_quicker() -> None:
    away = style(".tvx-toast.is-join", "tv-people.css")
    here = style(".tvx-toast.is-join.on", "tv-people.css")
    # By transition, never a keyframe: the film's controls take it away part-way, and it turns
    # back from where it got to.
    for state in (away, here):
        assert "animation" not in state
        assert set(_moves(state["transition"])) == {"opacity", "visibility", "transform"}
    assert "scale(.9)" in away["transform"] and "scale(1)" in here["transform"]
    # Past its place and back as it comes; straight out as it goes, in about half the time.
    spring = re.search(r"transform \S+ cubic-bezier\(([^)]*)\)", here["transition"])
    assert spring and float(spring[1].split(",")[1]) > 1
    assert _moves(away["transition"])["transform"] <= _moves(here["transition"])["transform"] / 1.5


def test_the_face_lands_first_then_the_words_then_the_ring_spreads() -> None:
    face = style(".tvp-join .tvp-av", "tv-people.css")["animation"]
    words = style(".tvp-join-say", "tv-people.css")["animation"]
    ring = style(".tvp-join .tvp-av:after", "tv-people.css")["animation"]
    assert ("tvp-land" in face, "tvp-say" in words, "tvp-ring" in ring) == (True, True, True)
    wait = [
        _seconds(re.sub(r"cubic-bezier\([^)]*\)", "", a).split()[2]) for a in (face, words, ring)
    ]
    assert wait == sorted(wait) and len(set(wait)) == 3
    # Nothing shows of the face or the words until their turn: the toast is not seen settling.
    assert "backwards" in face and "backwards" in words
    # The ring is the face's own, shown here though a small face has none.
    assert style(".tvp-av--m:after", "tv-people.css")["display"] == "none"
    assert style(".tvp-join .tvp-av:after", "tv-people.css")["display"] == "block"


def test_several_faces_land_one_after_another() -> None:
    first = style(".tvp-join .tvp-av", "tv-people.css")["animation"]
    second = style(".tvp-join .tvp-av + .tvp-av", "tv-people.css")
    third = style(".tvp-join .tvp-av + .tvp-av + .tvp-av", "tv-people.css")
    waits = [
        _seconds(re.sub(r"cubic-bezier\([^)]*\)", "", first).split()[2]),
        _seconds(second["animation-delay"]),
        _seconds(third["animation-delay"]),
    ]
    assert waits == sorted(waits) and len(set(waits)) == 3
    # They overlap, each edged in the toast's own ground.
    assert second["margin-left"].startswith("-")
    ground = re.search(r"rgb\([^)]*\)", style(".tvx-toast", "tv-app.css")["background"])
    assert ground and ground[0] in second["box-shadow"]


def test_one_more_lands_beside_faces_that_stay_as_they_are() -> None:
    assert style(".tvp-join .tvp-av.was", "tv-people.css")["animation"] == "none"
    assert style(".tvp-join .tvp-av.was:after", "tv-people.css")["animation"] == "none"
    # Nothing waits on a toast that is there already, and it swells once about them all.
    now = style(".tvp-join.is-more .tvp-join-faces .tvp-av", "tv-people.css")
    assert now["animation-delay"] == "0s"
    assert style(".tvp-join.is-more .tvp-join-say", "tv-people.css")["animation-delay"] == "0s"
    assert "tvp-more" in style(".tvx-toast.is-join.is-more", "tv-people.css")["animation"]


def test_the_joining_toast_moves_only_place_and_strength() -> None:
    sheet = text("tv-people.css")
    for name in _JOIN_FRAMES:
        bodies = re.findall(rf"@(?:-webkit-)?keyframes {name} \{{(.*)\}}", sheet)
        assert bodies, name
        for body in bodies:
            moved = set(re.findall(r"([a-z-]+):", body))
            assert moved <= {"opacity", "transform", "-webkit-transform"}, (name, moved)


def test_the_glint_is_for_a_tv_that_draws_glass_and_crosses_once() -> None:
    glint = medias(".tvx-toast.is-join.on:after", "tv-people.css", "animation", "tvp-glint")
    assert glint == [("@supports (--a: 0)",)]
    once = style(".tvx-toast.is-join.on:after", "tv-people.css", "@supports (--a: 0)")["animation"]
    assert "infinite" not in once


def test_with_motion_reduced_the_joining_toast_only_fades() -> None:
    for selector in (".tvx-toast.is-join", ".tvx-toast.is-join.on"):
        calm = style(selector, "tv-people.css", _REDUCED)
        assert calm["transform"] == "translate(-50%, 0)"
        assert set(_moves(calm["transition"])) == {"opacity", "visibility"}
    for selector in (
        ".tvx-toast.is-join.is-more",
        ".tvx-toast.is-join.on:after",
        ".tvp-join .tvp-av",
        ".tvp-join .tvp-av:after",
        ".tvp-join-say",
    ):
        assert style(selector, "tv-people.css", _REDUCED)["animation"] == "none"
