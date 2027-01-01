"""The pane over Watch's stylesheet (_you.css) and where Watch puts the pane (watch.html)."""

from __future__ import annotations

import re

import pytest

from mediaman.web.bundles import BUNDLES
from tests.helpers.assets import loaded_files
from tests.unit.web._css import CSS_DIR, px, rules, style, text, token

WEB = CSS_DIR.parents[1]
WATCH = (WEB / "templates/watch.html").read_text()
REDUCED = "(prefers-reduced-motion: reduce)"
PHONE = "(max-width: 699.98px)"


def _transitions() -> list[tuple[tuple[str, ...], str, str]]:
    return [
        (media, ", ".join(selectors), decls["transition"])
        for media, selectors, decls in rules("_you.css")
        if "transition" in decls
    ]


def test_with_reduced_motion_the_pane_and_its_views_come_and_go_at_once() -> None:
    calm = {sel: value for media, sel, value in _transitions() if media == (REDUCED,)}
    assert any(".you__panel" in sel and ".you__veil" in sel and ".you-view" in sel for sel in calm)
    for sel, value in calm.items():
        # The page's own rule is not enough: the pane's own transitions are more specific.
        assert value == "none !important", sel
    for still in (".you-view", ".you__panel"):
        assert style(still, "_you.css", REDUCED)["transform"] == "none", still


def test_the_pane_moves_only_by_transform_and_opacity_on_the_app_s_duration_tokens() -> None:
    for _, sel, value in _transitions():
        for part in value.split(","):
            prop, *rest = part.split()
            assert prop in {
                "opacity",
                "transform",
                "visibility",
                "background-color",
                "color",
                "none",
            }, (sel, part)
            assert re.search(
                r"var\(--dur(-fast|-slow)?\)|\b0s\b|^\s*none(\s*!important)?\s*$", part
            ), (sel, part)


def test_on_a_phone_the_sheet_is_dragged_by_the_finger_with_no_easing_in_the_way() -> None:
    for sel in (".you__grab", ".you__bar"):
        assert style(sel, "_you.css", PHONE)["touch-action"] == "none", sel


@pytest.mark.parametrize(
    ("sheet", "moved"),
    [
        ("_you.css", ".you__panel"),
        ("_you.css", ".you__veil"),
        ("_email_prompt.css", ".ep__panel"),
    ],
)
def test_no_rule_that_eases_a_sheet_wins_over_the_drag_that_moves_it(
    sheet: str, moved: str
) -> None:
    def weight(selector: str) -> int:
        return len(re.findall(r"\.[\w-]+", selector))

    ends = re.compile(re.escape(moved) + r"(\.is-dragged|:has\(.*\.is-dragged\))?$")
    eased, dragged = [], []
    for media, selectors, decls in rules(sheet):
        if "transition" in decls and media in ((), (PHONE,)):
            for sel in filter(ends.search, selectors):
                (dragged if "is-dragged" in sel else eased).append((weight(sel), sel))
                assert "is-dragged" not in sel or decls["transition"] == "none"
    assert dragged, f"{moved} is eased while a finger moves it"
    assert max(dragged)[0] > max(eased)[0], (dragged, eased)


def test_the_pane_stands_over_the_page_and_under_a_question_or_a_toast() -> None:
    def z(selector: str, sheet: str) -> int:
        value = style(selector, sheet)["z-index"]
        named = re.fullmatch(r"var\((--[\w-]+)\)", value)
        return int(token(named[1]) if named else value)

    pane = z(".you", "_you.css")
    assert int(token("--z-nav")) < pane
    assert (
        pane
        < z(".ui-confirm-overlay", "_ui_feedback.css")
        < z(".ui-toast-host", "_ui_feedback.css")
    )


def test_watch_loads_the_pane_s_script_before_the_one_that_starts_the_address() -> None:
    files = loaded_files(WATCH)
    assert files.index("js/watch/address.js") < files.index("js/watch/you.js")
    assert files.index("js/watch/you.js") < files.index("js/watch.js")
    assert "css/_you.css" in BUNDLES["app.css"]  # the pane is on every signed-in page
    assert '{% include "_you.html" %}' in WATCH.split("{% block overlays %}")[1]


def test_the_panel_is_one_size_and_a_view_fills_it() -> None:
    assert px(style(".you__panel", "_you.css")["--you-w"]) == 808
    view = style(".you-view", "_you.css")
    assert (view["position"], view["inset"]) == ("absolute", "0")
    # A page with a body of its own scrolls in it, not in the view around it.
    assert style(".you-view:has(> .stx__body)", "_you.css")["overflow"] == "hidden"
    assert style(".you .you-view .stx__body", "_you.css")["overflow-y"] == "auto"


def test_on_a_phone_the_panel_is_the_whole_screen() -> None:
    panel = style(".you__panel", "_you.css", PHONE)
    assert (panel["inset"], panel["border-radius"]) == ("0", "0")


def test_dragging_the_sheet_by_its_bar_or_handle_selects_no_text() -> None:
    for sel in (".you__bar", ".you__grab"):
        body = style(sel, "_you.css")
        assert body["user-select"] == "none", sel
        assert body["-webkit-user-select"] == "none", sel


def test_only_the_view_on_show_is_drawn() -> None:
    # A view draws no fill: the glass is the panel's, so the one not on show is out of sight whole.
    view = style(".you-view", "_you.css")
    assert "background" not in view
    assert (view["visibility"], view["opacity"]) == ("hidden", "0")
    on = style(".you-view.is-on", "_you.css")
    assert (on["visibility"], on["opacity"]) == ("visible", "1")


def test_a_view_transition_of_another_part_of_the_app_takes_none_of_the_pane_s_motion() -> None:
    moving = [
        sel
        for _, selectors, _ in rules("_you.css")
        for sel in selectors
        if "::view-transition" in sel or "view-transition-name" in sel
    ]
    assert moving
    assert all(sel.startswith("html[data-vt") for sel in moving), moving


def _press_after_hover(sheet: str) -> list[str]:
    """The :active rules of *sheet* that come before the hover rule of the same thing, which would then
    win over them under a desktop's mouse."""
    css = text(sheet)
    early = []
    for m in re.finditer(r"([^{}]*:active[^{}]*)\{", css):
        for sel in re.split(r",(?![^()]*\))", m.group(1)):
            hover = css.find(sel.strip().replace(":active", ":hover"))
            if hover > m.start():
                early.append(sel.strip())
    return early


def test_a_press_lights_on_a_desktop_too_as_it_comes_after_the_hover_rule() -> None:
    for sheet, pressed in (
        ("_you.css", (".you__back", ".you__close")),
        ("_panel_kept.css", (".yo-row", ".yo-mini")),
    ):
        lit = [
            s
            for _, sels, d in rules(sheet)
            if "background" in d
            for s in sels
            if s.endswith(":active")
        ]
        for name in pressed:
            assert any(s.endswith(name + ":active") for s in lit), name
    assert [s for s in _press_after_hover("_panel_kept.css") if ".yo-" in s] == []
    assert _press_after_hover("_you.css") == []


def test_a_pane_on_its_way_out_still_takes_the_taps_so_none_reach_the_page_behind() -> None:
    assert "pointer-events" not in style(".you", "_you.css")
    assert ".you:not(.is-open) {" not in (CSS_DIR / "_you.css").read_text()


def test_a_long_pane_title_ellipsizes_and_never_squeezes_the_back_label() -> None:
    bar = style(".you__bar", "_you.css")["grid-template-columns"]
    assert bar.startswith("minmax(max-content,") or bar.startswith("minmax(max-content ,")
    assert "minmax(0, auto)" in bar
    title = style(".you__title", "_you.css")
    assert title["overflow"] == "hidden"
    assert title["text-overflow"] == "ellipsis"


def test_the_thin_outline_round_the_pane_s_glass_fades_as_the_glass_does() -> None:
    for state in (".you", ".you.is-open"):
        rim = style(f"{state} .you__panel::after", "_you.css", "(min-width: 700px)")
        glass = ".you__panel::before" if state == ".you" else f"{state} .you__panel::before"
        faded = style(glass, "_you.css")
        assert (rim["opacity"], rim["transition"]) == (faded["opacity"], faded["transition"])
