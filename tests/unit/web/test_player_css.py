"""The player's stylesheet: text stays readable over a bright picture, and toasts and buttons
are never lost in it.

These read the stylesheet rules, since no layout engine runs here.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.unit.web._css import rules, style

CSS_DIR = Path(__file__).resolve().parents[3] / "src" / "mediaman" / "web" / "static" / "css"


def _text(name: str) -> str:
    return re.sub(r"/\*.*?\*/", "", (CSS_DIR / name).read_text(encoding="utf-8"), flags=re.S)


def _rule(css: str, selector: str) -> str:
    """The body of the first rule whose selector list is exactly `selector`."""
    m = re.search(rf"(?:^|[}}{{])\s*{re.escape(selector)}\s*\{{([^}}]*)\}}", css)
    assert m, f"no rule {selector}"
    return m.group(1)


def test_toasts_on_the_player_leave_its_bottom_controls_alone() -> None:
    # Wide pages and the phone Watch page send the stack to the bottom right, on the controls.
    css = _text("_ui_feedback.css")
    player = _rule(css, "html.has-player .ui-toast-host")
    assert re.search(r"(?<![\w-])bottom:\s*auto", player)
    assert re.search(r"(?<![\w-])right:\s*auto", player)
    assert re.search(r"(?<![\w-])top:\s*var\(--toast-top\)", player)


# The classes the script puts on html while a menu that opens up or the shortcuts, or the chooser, stand over the controls.
_OPEN = ".player-menu-open, .player-av-open"


def test_on_a_short_screen_toasts_stand_in_the_top_bar_while_a_menu_is_open() -> None:
    css = _text("_player.css")
    short = css[css.index("@media (max-height: 520px) {\n  html.has-player.player-menu-open") :]
    row = _rule(
        short,
        "html.has-player.player-menu-open .ui-toast-host",
    )
    assert re.search(r"(?<![\w-])top:\s*max\(12px", row)
    assert re.search(r"(?<![\w-])left:\s*auto", row)


def test_the_notice_that_the_original_was_converted_stands_at_the_foot_not_under_the_title() -> (
    None
):
    notice = _rule(
        _text("_player.css"),
        f"html.has-player:not({_OPEN}) .ui-toast-host:has(.player-notice)",
    )
    assert re.search(r"(?<![\w-])top:\s*auto", notice)
    assert re.search(r"(?<![\w-])bottom:\s*calc\(", notice)
    assert re.search(r"(?<![\w-])left:\s*50%", notice)
    # The app's own rule for the stack is left as it is for every other toast.
    assert re.search(
        r"(?<![\w-])top:\s*var\(--toast-top\)",
        _rule(_text("_ui_feedback.css"), "html.has-player .ui-toast-host"),
    )


def test_a_card_that_takes_the_focus_by_itself_shows_no_ring_but_its_buttons_keep_theirs() -> None:
    css = _text("_player.css")
    assert re.search(r"outline:\s*0", _rule(css, ".player-message:focus"))
    assert ".player-pill:focus-visible::before { outline: 2px" in re.sub(r"\s+", " ", css)


def test_the_quality_menu_is_wide_enough_for_a_rows_reason_on_one_line() -> None:
    # Absolutely placed in a narrow wrap, a menu with no width shrinks to its minimum and wraps word by word.
    css = _text("_player.css")
    width = _rule(css, ".player-menu[data-quality-menu]")
    assert re.search(r"(?<![\w-])width:\s*min\(340px,\s*calc\(100vw - 24px\)\)", width)


def _luminance(level: float) -> float:
    c = level / 255
    return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4


def _contrast(a: float, b: float) -> float:
    hi, lo = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


@pytest.mark.parametrize(
    ("bar", "row", "reach"),
    [
        # The subtitle ends 54 px into the top bar; the times end 82 px up the bottom one.
        (".player-top", ".player-subtitle", "var(--player-top) + 54px"),
        (".player-bottom", ".player-seek-row", "var(--player-foot) + 82px"),
    ],
)
def test_text_over_a_white_frame_keeps_aa_contrast(bar: str, row: str, reach: str) -> None:
    css = _text("_player.css")
    stops = re.search(r"linear-gradient\((.*)\);", _rule(css, bar)).group(1)
    assert f"calc({reach})" in stops
    scrims = [int(p) for p in re.findall(r"var\(--scrim\) (\d+)%", stops)]
    assert len(scrims) == 2
    frame = 255 * (1 - min(scrims) / 100)
    token = re.search(r"color:\s*var\(--([\w-]+)\)", _rule(css, row)).group(1)
    share = int(re.search(rf"--{token}:[^;]*?(\d+)%", css).group(1)) / 100
    assert _contrast(255 * share + frame * (1 - share), frame) >= 4.5


@pytest.mark.parametrize("track", ["::-webkit-slider-runnable-track", "::-moz-range-track"])
def test_the_volume_slider_draws_its_own_track(track: str) -> None:
    # Safari draws no track of its own on a dark page.
    css = _text("_player.css")
    assert re.search(r"(?<!-)appearance:\s*none", _rule(css, ".player-volume-slider"))
    body = _rule(css, f".player-volume-slider{track}")
    assert "height" in body and "background" in body


def test_a_long_menu_scrolls_inside_the_screen() -> None:
    menu = _rule(_text("_player.css"), ".player-menu")
    assert re.search(r"max-height:[^;]*100dvh", menu)
    assert re.search(r"overflow-y:\s*auto", menu)


def test_reduced_motion_is_not_overruled_by_a_later_rule() -> None:
    css = _text("_player.css")
    stilled = 0
    for block in re.finditer(r"@media \(prefers-reduced-motion: reduce\) \{(.*?)\n\}", css, re.S):
        for selectors, body in re.findall(r"([^{}]+)\{([^{}]*)\}", block.group(1)):
            if not re.search(r"(?<![\w-])animation:\s*none", body):
                continue
            for selector in re.split(r",\s*", selectors.strip()):
                stilled += 1
                for later, rule in re.findall(r"([^{}]+)\{([^{}]*)\}", css[block.end() :]):
                    if selector in re.split(r",\s*", later.strip()):
                        assert "animation:" not in rule, selector
    assert stilled


def test_the_skip_button_is_out_of_the_way_of_an_open_menu() -> None:
    css = _text("_player.css")
    hiding = next(
        (selectors, body)
        for selectors, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css)
        if '[aria-expanded="true"]' in selectors and ".player-skip" in selectors
    )
    assert re.search(r"visibility:\s*hidden", hiding[1])


def test_what_has_played_lies_over_the_bands() -> None:
    css = _text("_player.css")

    def level(selector: str) -> int:
        m = re.search(r"z-index:\s*(\d+)", _rule(css, selector))
        return int(m.group(1)) if m else 0

    assert level(".player-band") < level(".player-seek-played")


def test_an_intro_or_credits_band_is_a_lighter_stretch_of_the_bar_cut_off_at_its_ends() -> None:
    css = _text("_player.css")
    band = _rule(css, ".player-band")

    def share(selector: str) -> float:
        m = re.search(r"var\(--t1\) (\d+)%, transparent\)", _rule(css, selector))
        assert m, selector
        return int(m.group(1)) / 100

    def over(level: float, part: float) -> float:
        return level + (255 - level) * part

    fill = share(".player-band")
    for frame in (0, 45, 90):  # the bar's shade leaves no brighter frame under it
        track = over(frame, share(".player-seek-track::before"))
        buffered = over(track, share(".player-seek-buffered"))
        assert _contrast(over(track, fill), track) >= 1.5, frame
        assert _contrast(over(buffered, fill), buffered) >= 1.2, frame
    assert _contrast(over(255 * 0.2, fill), over(255 * 0.2, share(".player-seek-buffered"))) >= 1.3
    # The cuts are dark all through, not a tint over the fill.
    assert "border: solid var(--bg)" in band and "border-width: 0 2px" in band
    assert "padding-box" in band
    assert not re.search(r"\b(top|bottom|height|outline|box-shadow|z-index):", band)


def test_a_pill_s_focus_ring_follows_the_pill_and_not_the_taller_box_it_is_pressed_by() -> None:
    css = _text("_player.css")
    assert re.search(r"outline:\s*none", _rule(css, ".player-pill:focus-visible"))
    assert re.search(r"outline:\s*2px solid", _rule(css, ".player-pill:focus-visible::before"))
    # Forced colours draw outlines, so nothing there may take it away again.
    forced = css[css.index("@media (forced-colors: active)") :]
    assert "outline: none" not in forced


def test_the_question_over_the_credits_stands_clear_of_the_skip_button_on_a_phone() -> None:
    css = _text("_player.css")
    phone = css[css.index("@media (max-width: 600px) and (min-height: 600px)") :]
    skip = re.search(
        r"\.player-skip \{ right: 12px; bottom: calc\(var\(--player-foot\) \+ (\d+)", css
    )
    card = re.search(
        r"\.player-rate--beside \{[^}]*bottom: calc\(var\(--player-foot\) \+ (\d+)", phone
    )
    assert skip and card
    assert int(card.group(1)) >= int(skip.group(1)) + 44


def test_the_one_row_question_has_room_for_its_words_beside_the_next_episode_on_a_phone() -> None:
    css = _text("_player.css")
    block = css[
        css.index(
            "@media (min-width: 600.02px) and (max-width: 760px) and (max-height: 520px) and (orientation: landscape)"
        ) :
    ]
    taken = re.search(
        r"\.player-upnext[^{]*\.player-rate--beside \{[^}]*calc\(100% - (\d+)px\)", block
    )
    assert taken
    # The four thumbs in their frame, the close button, two gaps and the card's edges.
    assert 660 - int(taken.group(1)) - 188 - 44 - 2 * 8 - 18 >= 100


def test_the_menus_of_a_tvs_remote_stay_inside_a_low_screen() -> None:
    css = _text("_player.css")
    menus = re.findall(r"\.player\.is-away \.player-bottom \.player-menu \{([^}]*)\}", css)
    assert len(menus) == 2
    for body in menus:
        foot = int(re.search(r"bottom: (\d+)px", body).group(1))
        taken = int(re.search(r"max-height: calc\(100dvh - (\d+)px\)", body).group(1))
        assert taken >= foot + 12


def test_the_page_behind_a_tvs_card_is_dimmed_under_its_bar() -> None:
    css = _text("_player.css")
    rules = {" ".join(s.split()): b for s, b in re.findall(r"([^{}]+)\{([^{}]*)\}", css)}
    # No rule takes the dim away while the title plays elsewhere.
    for selector, body in rules.items():
        if ".is-away" in selector and ".player-dim" in selector:
            assert "display: none" not in body
    assert (
        float(
            re.search(
                r"opacity: ([.\d]+)", rules[".player:is(.is-lost, .is-gone) .player-dim"]
            ).group(1)
        )
        >= 0.5
    )
    under = int(re.search(r"z-index: (\d+)", rules[".player.is-away .player-dim"]).group(1))
    over = rules[".player.is-away :is(.player-top, .player-message)"]
    assert int(re.search(r"z-index: (\d+)", over).group(1)) > under


def test_a_control_that_is_off_looks_off_on_a_phone() -> None:
    css = _text("_player.css")
    assert not re.search(r"\.is-away \.player-chapters \{[^}]*opacity: 1", css)
    for selector in re.findall(r"([^{}]+)\{ opacity: 0; visibility: hidden; \}", css):
        if selector.strip().endswith(".player-chapters"):
            assert ":not(.is-away)" in selector


def test_try_again_in_the_sheet_stands_out_from_its_box() -> None:
    css = _text("_play_on.css")
    tokens = _text("_tokens.css")

    def grey(body: str) -> int:
        name = re.search(r"background:[^;]*var\(--(s\d)\)", body).group(1)
        return int(re.search(rf"--{name}:\s*#(..)", tokens).group(1), 16)

    box = grey(_rule(css, ".play-on__say"))
    assert _contrast(grey(_rule(css, ".play-on__say .btn--secondary")), box) >= 1.2


def _px(body: str, prop: str) -> int:
    return int(re.search(rf"(?<![\w-]){prop}:\s*(-?\d+)px", body).group(1))


def test_every_control_fits_the_row_at_the_common_phone_widths_after_the_steps() -> None:
    # With every control showing (Subtitles, next, TV button), work out the row's room from the
    # step rules and the base rules, as player.js's measure does: what is left must not be < 0.
    css = _text("_player.css")
    btn = _px(_rule(css, ".player-btn"), "min-width")
    pill_min = _px(_rule(css, ".player-pill"), "min-width")
    phone_pad = 2 * int(
        re.search(
            r"\.player-pill \{ padding: 0 (\d+)px; \}", css.split("@media (max-width: 600px)")[1]
        ).group(1)
    )
    row = ".player:not(.is-away) .player-controls"
    tight_pad = 2 * int(
        re.search(
            r"padding: 0 (\d+)px", _rule(css, f"{row}.is-tight .player-opt .player-pill")
        ).group(1)
    )
    assert "margin-inline" not in _rule(css, f"{row}.is-tight")
    tight_bleed = -2 * _px(_rule(css, f"{row}.is-to-edge"), "margin-inline")
    # Widest words in the pills at 13 px: "Subtitles" and a resolution such as "1080p".
    words = (64, 40)
    gap_at = lambda w: 0 if w < 420 else 2  # noqa: E731  the narrow-phone rule and the 600 px rule

    def left(width: int, steps: int) -> int:
        buttons = 7 - (1 if steps >= 1 else 0) - (2 if steps >= 4 else 0)  # mute, then skips
        pad = tight_pad if steps >= 2 else phone_pad
        pills = sum(max(pill_min, t + pad) for t in words)
        gap = 0 if steps >= 2 else gap_at(width)
        room = width - 24 + (tight_bleed if steps >= 3 else 0)
        return room - buttons * btn - pills - gap * 9

    for width in (320, 360, 402, 440):
        assert left(width, 4) >= 0, width
    # The steps are what make it fit: with none of them the row is too full at 320.
    assert left(320, 0) < 0


def test_the_chooser_s_rows_light_up_under_a_pointer_that_hovers_only() -> None:
    css = _text("_player.css")
    hovering = "".join(
        m.group(1) for m in re.finditer(r"@media \(hover: hover\) \{(.*?)\n\}", css, re.S)
    )
    for selector in (".player-av-row:hover", ".player-av-link:hover"):
        assert selector in hovering
        assert css.count(selector + " {") == hovering.count(selector + " {")


def test_the_chooser_of_a_tvs_remote_leaves_moving_and_out_of_reach_on_a_wide_screen() -> None:
    body = _rule(_text("_player.css"), ".tv-rem .player-av.is-leaving")
    assert "animation: player-drop" in body
    assert "pointer-events: none" in body


def test_under_reduced_motion_the_spinner_over_a_held_frame_comes_at_once() -> None:
    # Waiting before the spinner reads as a frozen picture to someone who sees no motion.
    waits = [
        where
        for where, sels, decls in rules("_player.css")
        if "transition-delay" in decls
        and any(".is-held" in s and "player-spinner" in s for s in sels)
    ]
    assert waits
    assert set(waits) == {("(prefers-reduced-motion: no-preference)",)}


def test_the_dim_of_the_phones_sheet_leaves_as_the_sheet_does() -> None:
    closing = style(".play-on:popover-open", "_play_on.css")
    # It takes no press meant for the page under it while it sinks away.
    assert closing["pointer-events"] == "none"
    dim = style(".play-on:popover-open::backdrop", "_play_on.css")
    assert closing["animation"].split()[1:] == dim["animation"].split()[1:]
    # Where less is to move, it goes at once.
    still = style(".play-on:popover-open", "_play_on.css", "(prefers-reduced-motion: reduce)")
    assert still["display"] == "none"


def test_the_no_chromecast_line_fades_in_only_where_motion_is_welcome() -> None:
    line = ".play-on__text small.is-new"
    assert "play-on-fade" in style(line, "_play_on.css")["animation"]
    assert style(line, "_play_on.css", "(prefers-reduced-motion: reduce)")["animation"] == "none"


def test_the_cards_of_a_tvs_remote_stay_between_the_bar_and_the_words() -> None:
    away = ".player.is-away :is(.player-upnext, .player-rate)"
    cards = style(away, "_player.css")
    # Raised by the bar's height, and no taller than what is left under the words at the top.
    foot = re.fullmatch(r"var\(--away-foot, \d+px\)", cards["bottom"])
    assert foot
    assert re.fullmatch(
        rf"calc\(100vh - {re.escape(foot[0])} - var\(--away-head, \d+px\)\)", cards["max-height"]
    ), cards["max-height"]
    # At no size is one, or the skip button, let down over the controls.
    lowered = [
        (where, sel, decls["bottom"])
        for where, sels, decls in rules("_player.css")
        for sel in sels
        if sel.startswith(".player.is-away")
        and re.search(r"player-(skip|upnext)\)?$", sel)
        and "bottom" in decls
    ]
    assert lowered
    for where, sel, bottom in lowered:
        assert bottom == "auto" or re.search(r"var\(--(away|player)-foot", bottom), (where, sel)


def test_a_language_view_s_middle_scrolls_and_its_answer_stays_at_the_foot() -> None:
    # On a phone on its side the glass is the screen's height: what does not fit scrolls.
    middle = style(".lp-scroll", "_player.css")
    assert middle["overflow-y"] == "auto"
    assert middle["min-height"] == "0"
    assert style(".lp-acts--end", "_player.css")["flex"] == "none"


def test_on_a_phone_a_track_row_is_one_height_with_one_line_or_two() -> None:
    css = _text("_player.css")
    phone = css[
        css.index(
            "@media (max-width: 699.98px)", css.index(".player-av-col > .player-menu-title") - 3000
        ) :
    ]
    assert "min-height: 56px" in _rule(phone, ".player-av-list > .player-av-row")
    assert ".player-av-row:has(> .player-av-text > .player-av-sub)" not in css


def test_the_script_sets_the_classes_the_toast_rules_wait_on() -> None:
    js = (CSS_DIR.parent / "js" / "player.js").read_text(encoding="utf-8")
    css = _text("_player.css")
    for cls in ("player-menu-open", "player-av-open"):
        assert f"classList.toggle('{cls}'" in js
        assert f"html.has-player.{cls} .ui-toast" in css


@pytest.mark.parametrize("media", ["(max-width: 900px)", "(pointer: coarse)"])
@pytest.mark.parametrize("opened", ["html.player-menu-open", "html.player-av-open"])
def test_the_seek_row_faded_under_an_open_menu_takes_no_taps(media: str, opened: str) -> None:
    # A tap beside the menu then closes it, and never seeks the hidden bar.
    faded = style(f"{opened} .player-seek-row", "_player.css", media)
    assert faded.get("opacity") == "0"
    assert faded.get("pointer-events") == "none"


def test_a_swelled_pills_glass_goes_with_the_controls_as_they_hide() -> None:
    # While a pill swells its glass is drawn by the swell (core/swell.js), not the pill: left
    # standing, a pill the pointer rests on would stay over the picture once the controls hide.
    assert style(".player.is-idle .player-chrome .swell > *", "_player.css")["opacity"] == "0"
    assert "opacity" in style(".player-chrome .swell > *", "_player.css")["transition"]


def test_a_control_drawn_narrower_than_44px_keeps_a_44px_wide_tap_area() -> None:
    sheet = "_player.css"
    narrow = [
        (where, sel, int(decls["min-width"].removesuffix("px")))
        for where, sels, decls in rules(sheet)
        for sel in sels
        if ".player-btn" in sel
        and not sel.endswith("::after")
        and decls.get("min-width", "").endswith("px")
        and int(decls["min-width"].removesuffix("px")) < 44
    ]
    assert narrow
    for where, sel, width in narrow:
        reach = style(f"{sel}::after", sheet, where)
        sides = reach["inset"].split()[-1]
        assert reach.get("content") and reach.get("position") == "absolute", sel
        assert width + 2 * -int(sides.removesuffix("px")) >= 44, sel
