"""The pane over Watch's stylesheet (_you.css) and where Watch puts the pane (watch.html)."""

from __future__ import annotations

import re

from tests.helpers.assets import loaded_files
from tests.unit.web._css import CSS_DIR, _top_level, rules, style, text, token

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


def test_with_reduced_motion_the_pane_and_its_views_only_fade_on_the_fast_duration() -> None:
    calm = {
        sel: {"transition": value} for media, sel, value in _transitions() if media == (REDUCED,)
    }
    assert {".you-view", ".you-view.is-on"} <= set(calm)
    assert any(".you__panel" in sel and ".you__veil" in sel for sel in calm)
    for sel, decls in calm.items():
        for part in decls["transition"].split(","):
            prop, duration = part.split()[:2]
            assert prop in {"opacity", "visibility"}, (sel, part)
            assert duration in {"var(--dur-fast)", "0s"}, (sel, part)
        # The page's own reduced motion cuts every transition to nothing; the pane's fade must win.
        assert "!important" in decls["transition"], sel
    # What slides in full motion stands still.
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
            assert re.search(r"var\(--dur(-fast|-slow)?\)|\b0s\b|^\s*none\s*$", part), (sel, part)


def test_on_a_phone_the_sheet_is_dragged_by_the_finger_with_no_easing_in_the_way() -> None:
    for sel in (".you__grab", ".you__bar"):
        assert style(sel, "_you.css", PHONE)["touch-action"] == "none", sel
    assert style(".you__panel.is-dragged", "_you.css", PHONE)["transition"] == "none"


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
    assert "css/_you.css" in files
    assert '{% include "_you.html" %}' in WATCH.split("{% block overlays %}")[1]


def test_settings_opens_wider_than_history_and_profile_keeps_the_narrow_panel() -> None:
    sizes = ("--you-narrow", "--you-wide", "--you-wider")
    px = {k: int(v[:-2]) for k, v in style(".you", "_you.css").items() if k in sizes}
    assert px["--you-narrow"] < px["--you-wide"] < px["--you-wider"] <= 1100
    panes = WEB / "templates/panes"
    widths = {}
    for name in ("profile", "history", "settings"):
        tag = re.search(
            r'<div class="you-view" data-view="' + name + r'"[^>]*>',
            (panes / f"_{name}.html").read_text(),
        )
        widths[name] = re.findall(r"\sdata-(wide|wider)\b", tag.group(0))  # type: ignore[union-attr]
    assert widths == {"profile": [], "history": ["wide"], "settings": ["wider"]}


def test_dragging_the_sheet_by_its_bar_or_handle_selects_no_text() -> None:
    for sel in (".you__bar", ".you__grab"):
        body = style(sel, "_you.css")
        assert body["user-select"] == "none", sel
        assert body["-webkit-user-select"] == "none", sel


def _at(value: str, d: int) -> float:
    """A calc() of --dir worked out for a view whose --dir is *d*, its units dropped."""
    expr = re.sub(r"var\(--dir(?:, 1)?\)", str(d), value).replace("calc", "").replace("%", "")
    assert re.fullmatch(r"[\d\s.+\-*/()]+", expr), value
    return float(eval(expr))


def test_a_step_pushes_the_new_view_over_the_old_which_slips_a_little_way_under_and_fades() -> None:
    view = style(".you-view", "_you.css")
    shift = re.fullmatch(r"translateX\((.*)\)", view["transform"])[1]
    # The deeper view, on the right (--dir 1), comes or goes the full width, on top.
    assert _at(shift, 1) == 100
    # The shallower, on the left (--dir -1), slips a short way under it.
    assert -40 <= _at(shift, -1) <= -20
    assert _at(view["z-index"], 1) > _at(view["z-index"], -1)


def test_views_on_the_glass_never_show_their_words_through_each_other() -> None:
    # A view draws no fill: the glass is the panel's, so no view covers the one under it.
    assert "background" not in style(".you-view", "_you.css")
    # Whichever way a step goes, the view it leaves fades out, the width step included (watch/you.js
    # moves it then, and leaves its fade to this sheet).
    assert style(".you-view", "_you.css")["opacity"] == "0"
    assert style(".you-view.is-on", "_you.css")["opacity"] == "1"
    for media in (None, REDUCED):
        gone = _opacity_timing(style(".you-view", "_you.css", media)["transition"])
        come = _opacity_timing(style(".you-view.is-on", "_you.css", media)["transition"])
        # The view a step leaves is gone before the one it brings starts to show.
        assert gone[0] + gone[1] <= come[1], media
        if media is None:
            # and the new one is in place by the end of the push
            assert come[0] + come[1] <= _seconds("var(--dur-slow)") + 1e-9


def _seconds(value: str) -> float:
    """A time of the sheet, its duration tokens put in, in seconds."""
    expr = re.sub(r"var\((--[\w-]+)\)", lambda m: token(m[1]).removesuffix("s"), value)
    expr = expr.replace("calc", "").removesuffix("s")
    assert re.fullmatch(r"[\d\s.+\-*/()]+", expr), value
    return float(eval(expr))


def _opacity_timing(transition: str) -> tuple[float, float]:
    """The duration and the delay of the opacity in *transition*."""
    part = next(
        p for p in _top_level(transition.replace("!important", ""), ",") if p.startswith("opacity")
    )
    times = [t for t in _top_level(part, " ")[1:] if re.match(r"(calc\(|var\(--dur|[\d.]+s$)", t)]
    return _seconds(times[0]), _seconds(times[1]) if len(times) > 1 else 0.0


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
        ("_profile.css", (".yo-row", ".yo-tile")),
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
    assert _press_after_hover("_profile.css") == []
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
