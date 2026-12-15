"""What the title detail overlay's stylesheets have to hold for its parts to fit, stay reachable
and stay put, read as rules: selectors and declarations, per media query."""

from __future__ import annotations

import re
from pathlib import Path

from tests.unit.web._css import px, rgb, rules, style, token

STYLES = Path(__file__).resolve().parents[3] / "src/mediaman/web/static/css"
SHEETS = ("_watch_detail.css", "_watch_cast.css")
PHONE = "(max-width: 699.98px)"


def _rules(media: str | None = None) -> list[tuple[list[str], str]]:
    """The (selectors, declarations) of the sheets outside any `@media`, or of those inside every
    `@media` whose query holds *media*."""
    css = "".join((STYLES / name).read_text(encoding="utf-8") for name in SHEETS)
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    blocks = re.findall(r"@media ([^{]+)\{((?:[^{}]*\{[^{}]*\})*)\s*\}", css)
    text = (
        "".join(body for query, body in blocks if media in query)
        if media
        else re.sub(r"@media [^{]+\{(?:[^{}]*\{[^{}]*\})*\s*\}", "", css)
    )
    return [
        ([s.strip() for s in head.split(",")], body)
        for head, body in re.findall(r"([^{}]+)\{([^{}]*)\}", text)
    ]


def _of(selector: str, media: str | None = None) -> str:
    return "".join(body for selectors, body in _rules(media) if selector in selectors)


def test_a_phone_shows_which_episodes_are_watched_or_in_progress() -> None:
    assert "display: none" not in _of(".ttl .watch-ep__state", PHONE)
    assert "display: none" not in _of(".ttl .watch-eprow > .mk-ep", PHONE)
    assert "brightness" in _of(".ttl .watch-ep--watched .watch-ep__thumb > img")


def test_a_cut_off_description_opens_by_more_with_every_pointer_and_by_nothing_else() -> None:
    assert "display: none" in _of(".ttl-more")
    assert "display: block" in _of(".watch-eprow:has(> .watch-ep.is-long) > .ttl-more")
    opens = [
        selector
        for media in (None, "hover")
        for selectors, body in _rules(media)
        for selector in selectors
        if ".ttl-clamp" in selector and "max-height: var(--full" in body
    ]
    assert opens == [".is-open > .ttl-clamp", ".is-open > .watch-ep > .ttl-clamp"]


def test_the_buttons_of_a_title_held_never_stand_beside_the_thumbs_below_820() -> None:
    thumbs = ".ttl__main > :is(.rate"
    assert not any(h.startswith(thumbs) for hs, _ in _rules("(min-width: 700px)") for h in hs)
    assert any(h.startswith(thumbs) for hs, _ in _rules("(min-width: 820px)") for h in hs)


def test_a_season_to_be_ticked_is_tall_enough_for_a_finger() -> None:
    assert "min-height: 56px" in _of(".season-chip")
    assert "min-height: 44px" in _of(".season-pick__go")


def test_close_stands_above_a_trailer_and_not_on_it() -> None:
    sticky = "(max-width: 699.98px), (max-height: 500px)"
    assert "padding: var(--ttl-bar) 0" in _of(".ttl__player", sticky)
    assert "height: var(--ttl-bar)" in _of(".ttl__bar")
    # Elsewhere a strip slides up out of the sheet, and nothing that takes part in layout changes.
    wide = "(min-width: 700px) and (min-height: 500.02px)"
    assert "transform: translateY(var(--strip))" in _of(".ttl__sheet::before", wide)
    assert "transform: none" in _of(".ttl.is-trailer .ttl__sheet::before", wide)
    assert "overflow: visible" in _of(".ttl__sheet", wide)
    close = _of(".ttl.is-trailer .ttl__close", wide)
    assert "scale:" in close and "width" not in close
    # The strip ends at the window's top: a ring outside the button would be cut.
    assert re.search(r"outline-offset:\s*-", _of(".ttl.is-trailer .ttl__close:focus-visible", wide))


def test_close_stays_on_screen_on_a_phone_either_way_up() -> None:
    assert "position: sticky" in _of(".ttl__bar", "(max-width: 699.98px), (max-height: 500px)")
    # A scroll container of its own would hold the bar at the sheet's top instead.
    assert re.search(r"overflow:\s*clip", _of(".ttl__sheet"))


def test_close_never_stands_on_a_button_that_scrolls_under_it() -> None:
    sticky = "(max-width: 699.98px), (max-height: 500px)"
    assert "opacity: 1" in _of(".ttl.is-past .ttl__bar::before", sticky)
    # What the bar hides takes no presses through it.
    assert "pointer-events: auto" in _of(".ttl.is-past .ttl__bar", sticky)
    assert "scroll-padding-top: var(--ttl-bar)" in _of(".ttl", sticky)


def test_the_title_s_mark_is_round_as_play_on_a_tv_is() -> None:
    round_ = style(
        ".ttl__actions > :is(.btn, .skel--pill):is(.ttl__play-on, .mk-title)", "_watch_detail.css"
    )
    assert (round_["width"], round_["height"], round_["border-radius"]) == ("44px", "44px", "50%")


def test_watched_is_the_same_soft_blue_on_the_title_s_mark_and_an_episode_s() -> None:
    title = style(
        ':is(.ttl__actions, .rec-spot__actions) > .btn.mk-title[aria-pressed="true"]',
        "_watch_detail.css",
    )
    ring = style('.mk-ep[aria-pressed="true"] .mk-ep__ring', "_watch_detail.css")
    for paint in ("background", "border-color", "color"):
        assert title[paint] == ring[paint] and "accent" in title[paint], paint
    # Unwatched, a ring is empty.
    assert "background" not in style(".mk-ep__ring", "_watch_detail.css")


def test_an_episode_s_mark_is_44px_to_press_around_a_30px_ring() -> None:
    hit = style(".mk-ep", "_watch_detail.css")
    ring = style(".mk-ep__ring", "_watch_detail.css")
    assert (hit["width"], hit["height"], ring["width"], ring["height"]) == (
        "44px",
        "44px",
        "30px",
        "30px",
    )


def test_reduced_motion_changes_a_mark_without_drawing_or_popping_it() -> None:
    still = style(".mk *", "_watch_detail.css", "(prefers-reduced-motion: reduce)")
    assert (still["transition"], still["animation"]) == ("none !important", "none !important")


def test_the_thumbs_stand_out_of_the_flow_so_their_words_move_nothing() -> None:
    wide = {", ".join(heads): body for heads, body in _rules("(min-width: 820px)")}
    thumbs = wide[".ttl__main > :is(.rate, .ttl__rate-skel)"]
    beside = ":is(.ttl__actions, .ttl__under, .ttl__ratings)"
    room = wide[f".ttl__main:has(> :is(.rate, .ttl__rate-skel)) > {beside}"]
    assert "position: absolute" in thumbs
    held, kept = (int(re.findall(r"(?:width|right): ([1-9]\d*)px", b)[0]) for b in (thumbs, room))
    assert kept > held


def _z(selector: str) -> int:
    return int(re.findall(r"z-index: (\d+)", _of(selector))[0])


def test_a_level_s_tip_is_drawn_over_the_hero_s_shade_and_a_trailer_it_reaches_up_into() -> None:
    # The hero holds no stacking of its own where it is not clipped, so they meet the thumbs there.
    wide = {", ".join(heads): body for heads, body in _rules("(min-width: 820px)")}
    thumbs = re.search(r"z-index: (\d+)", wide[".ttl__main > :is(.rate, .ttl__rate-skel)"])
    assert thumbs and max(_z(".ttl__head"), _z(".ttl__player")) < int(thumbs[1]) < _z(".ttl__bar")


def test_a_title_on_its_way_out_takes_no_second_press_of_close() -> None:
    assert "pointer-events: none" in _of(".ttl.is-leaving > *")


def test_the_line_held_for_ratings_draws_nothing_in_any_colours() -> None:
    every = [
        selector
        for media in (None, "(forced-colors: active)")
        for selectors, _ in _rules(media)
        for selector in selectors
    ]
    # Nothing stands in it for a rating the title may not have, so forced colours have nothing to outline.
    assert not [
        s for s in every if s.startswith(".ttl__ratings-wait") and s != ".ttl__ratings-wait"
    ]
    assert not re.search(r"background|border|outline|box-shadow", _of(".ttl__ratings-wait"))
    assert not _of(".ttl__ratings-wait", "(forced-colors: active)")


def test_metascore_is_said_shorter_on_a_phone_and_still_read_in_full() -> None:
    assert "clip-path: inset(50%)" in _of(".ttl-rating__full", PHONE)
    assert "attr(data-brief)" in _of(".ttl-rating__brief::after", PHONE)
    assert not _of(".ttl-rating__full") + _of(".ttl-rating__brief::after")


def test_what_waits_for_room_comes_at_once_where_nothing_moves() -> None:
    for line in (
        ".season-pick__why.fade-in",
        ".season-pick__out > .fade-in",
    ):
        assert "animation-delay: var(--dur)" in _of(line)
        assert "animation-delay: 0s" in _of(line, "prefers-reduced-motion")
    # An error kept for its room alone is not seen.
    assert "opacity: 0" in _of(".ttl__error[inert]") and "opacity: 0" in _of(".ttl__note[inert]")


def test_the_line_under_the_button_fades_in_its_place_without_waiting() -> None:
    assert "animation-delay" not in _of(".ttl__under > .fade-in")
    assert "animation-duration: var(--dur-fast)" in _of(".ttl__under > .fade-in")


def test_the_line_under_the_button_comes_in_place_and_at_once_under_reduced_motion() -> None:
    assert "animation: none" in _of(".ttl__under > .fade-in", "prefers-reduced-motion")


def test_the_seasons_button_is_one_width_in_every_state() -> None:
    way = "".join(
        body for heads, body in _rules() if ".season-pick__go:is(.is-queued" in ", ".join(heads)
    )
    queued = re.search(r"min-width:\s*(\d+)px", way)
    counted = re.search(r"min-width:\s*(\d+)px", _of(".season-pick__go"))
    assert queued and counted and queued.group(1) == counted.group(1)


def test_select_all_is_lit_only_while_it_has_something_to_do() -> None:
    assert "color: var(--t3)" in _of('.season-pick__all[aria-disabled="true"]')


def test_a_page_opened_over_a_playing_trailer_never_shows_its_own_picture_first() -> None:
    film = ".ttl.is-film:not(.is-melting) .ttl__hero > :is(.ttl__art, .ttl__fill)"
    rules = [body for selectors, body in _rules() if ", ".join(selectors) == film]
    assert len(rules) == 1
    assert "opacity: 0" in rules[0] and "transition: none" in rules[0]


def test_the_dim_behind_a_title_sent_aside_holds_then_fades_before_the_sheet_goes() -> None:
    # The sheet is hidden --dur-slow (250 ms) after it goes aside: the dim's delay and fade fit in that.
    tokens = {"--dur-fast": 150, "--dur": 200, "--dur-slow": 250}
    rule = re.search(
        r"transition:\s*opacity var\((--dur[-a-z]*)\) [^;]*? (\d+)ms",
        _of(".ttl.is-aside + .ttl__dim"),
    )
    assert rule, "no held fade"
    delay = int(rule.group(2))
    assert delay >= 80
    assert delay + tokens[rule.group(1)] <= tokens["--dur-slow"]


def test_a_trailers_loading_mark_hides_the_frame_s_own_page_and_takes_no_clicks() -> None:
    mark = style(".ttl__wait", "_watch_detail.css")
    assert mark["pointer-events"] == "none"
    # Opaque, so an error page the frame shows before the trailer never shows through.
    fill = re.fullmatch(r"var\((--[\w-]+)\)", mark["background"])
    assert fill
    colour = rgb(token(fill[1]))
    assert len(colour) == 3 or colour[3] == 1, colour


def test_on_a_phone_the_sheet_rises_and_falls_the_screen_s_height_not_its_own() -> None:
    # A sheet many screens tall moved by its own height is off screen for most of the motion.
    css = (STYLES / "_watch_detail.css").read_text(encoding="utf-8")
    for name, edge in (("ttl-sheet-up", "from"), ("ttl-sheet-down", "to")):
        frame = re.search(r"@keyframes " + name + r"\s*\{\s*" + edge + r"\s*\{([^}]*)\}", css)
        assert frame and frame[1].strip() == "transform: translateY(100dvh);", name


def test_at_every_width_the_page_never_shows_through_the_sheet() -> None:
    # Safari draws no blur in the scrolling overlay, so glass there shows the page's words crisp,
    # on a tablet as on a phone.
    for part in (".ttl__sheet", ".ttl.is-film .ttl__sheet::after"):
        drawn = style(part, "_watch_detail.css")
        assert drawn["background"] == "var(--g-opaque)", part
        assert "backdrop-filter" not in drawn and "-webkit-backdrop-filter" not in drawn
        for _, sels, decls in rules("_watch_detail.css"):
            if part in sels:
                assert decls.get("background", "var(--g-opaque)") == "var(--g-opaque)", part
    assert token("--g-opaque") == "rgb(var(--g-tint))"


def test_on_a_wide_screen_the_place_held_for_a_download_s_state_takes_the_row_as_the_state_does() -> (
    None
):
    wide = "(min-width: 700px)"
    held = ":is(.dl-state, .ttl__asking, .dl-progress):first-child"
    assert style(f".ttl__actions > {held}", "_watch_detail.css", wide)["grid-column"] == "1 / -1"
    # The buttons pair under it alike, an odd one out across the row.
    pairs = f".ttl__actions:has(> {held}) > :nth-last-child(1 of :not(.mk-title)):nth-child(even of :not(.mk-title))"
    assert style(pairs, "_watch_detail.css", wide)["grid-column"] == "1 / -1"


def test_on_a_wide_screen_a_download_s_block_reaches_over_the_mark_and_holds_the_mark_under_it() -> (
    None
):
    wide = "(min-width: 700px)"
    held = ":is(.dl-state, .ttl__asking, .dl-progress):first-child"
    over = style(f".ttl__actions:has(> .mk-title) > {held}", "_watch_detail.css", wide)
    assert over["margin-right"] == "-54px", "its right end is the mark's"
    assert (
        style(".ttl__actions:has(> .mk-title)", "_watch_detail.css", wide)["padding-right"]
        == "54px"
    )
    # The pill, 6px, the 18px line of figures and the row's gap of 10px.
    mark = style(
        ".ttl__actions:has(> .dl-progress:first-child) > .mk-title", "_watch_detail.css", wide
    )
    assert mark["top"] == "78px"
    block = style(".ttl__actions > .dl-progress", "_watch_detail.css")
    assert (block["gap"], block["width"]) == ("6px", "auto")
    assert (
        style(".ttl__actions > .dl-progress > .dl-progress__line", "_watch_detail.css")["height"]
        == "18px"
    )


def test_the_sheet_s_handle_shows_on_a_phone_only_and_the_sheet_follows_the_finger_at_once() -> (
    None
):
    assert style(".ttl__grab", "_watch_detail.css")["display"] == "none"
    grab = style(".ttl__grab", "_watch_detail.css", PHONE)
    assert (grab["display"], grab["touch-action"]) == ("block", "none")
    assert style(".ttl__sheet.is-dragged", "_watch_detail.css", PHONE)["transition"] == "none"


def test_the_languages_line_s_buttons_start_in_line_with_its_words_when_they_wrap() -> None:
    pad = re.search(r"padding: 0 (\d+)px", _of(".ttl__retry"))
    assert pad
    player = (STYLES / "_player.css").read_text(encoding="utf-8")
    add = re.search(r"\.lp-langs-add \{([^}]*)\}", player)
    assert add and "padding" not in add[1]
    pulled = f"margin: -12px -{pad[1]}px"
    assert pulled in add[1] and pulled in _of(".lp-langs-again")


def test_the_languages_line_s_focus_rings_keep_clear_of_the_words_above_when_they_wrap() -> None:
    # The buttons' 44px boxes reach 12px up into the line above, so a ring round the box would
    # cross its words; the ring is drawn nearer the button's own words, inside that reach.
    gap = px(style(".ttl__credit.lp-langs", "_watch_detail.css")["row-gap"])
    margins = {
        ".lp-langs-add": style(".lp-langs-add", "_player.css")["margin"],
        ".lp-langs-again": style(".lp-langs-again", "_watch_detail.css")["margin"],
    }
    for button, margin in margins.items():
        assert style(f"{button}:focus-visible", "_watch_detail.css")["outline"] == "none"
        ring = style(f"{button}:focus-visible::after", "_watch_detail.css")
        assert ring["border"].startswith("2px solid")
        reach = -px(margin.split()[0]) - px(ring["inset"].split()[0])
        assert gap - reach >= 4, (button, reach, gap)


def test_on_a_phone_toasts_stand_clear_of_the_add_a_language_sheet_at_its_foot() -> None:
    sheet = style(".player-av.lp-dialog", "_player.css", PHONE)
    assert sheet["top"] == "auto" and sheet["bottom"] == "0"
    # On Watch the stack stands at the foot; over the sheet it is carried up by its own height and
    # the screen's, so it ends where it began, and moves there rather than jumps.
    foot = style("html.has-watch-search .ui-toast-host", "_ui_feedback.css", PHONE)
    assert foot["top"] == "auto" and foot["bottom"] == "var(--toast-foot)"
    assert "safe-area-inset-bottom" in foot["--toast-foot"]
    # Whatever raises the foot (the TV bar, Settings' save bar) raises it by the same property, so
    # the lift, which takes it off again, still lands the stack just under the top of the screen.
    tv = style("html.has-tv-mini.has-watch-search .ui-toast-host", "_tv_remote.css", PHONE)
    assert "bottom" not in tv and "68px" in tv["--toast-foot"]
    saved = style("html[data-save-bar] .ui-toast-host", "_ui_feedback.css", PHONE)
    assert saved["bottom"] == "var(--toast-foot)" and "--save-bar" in saved["--toast-foot"]
    over = "html.has-watch-search.has-lang-sheet:not(.has-player):not(.has-tv-rem) .ui-toast-host"
    host = style(over, "_ui_feedback.css", PHONE)
    assert "top" not in host and "bottom" not in host
    lift = host["translate"]
    assert lift.startswith("0 calc(") and "100% - 100dvh" in lift
    assert "safe-area-inset-top" in lift and "var(--toast-foot)" in lift
    assert "safe-area-inset-bottom" not in lift
    glide = style(
        "html.has-watch-search:not(.has-player) .ui-toast-host",
        "_ui_feedback.css",
        f"(prefers-reduced-motion: no-preference) and {PHONE}",
    )
    assert glide["transition"] == "translate var(--dur-slow) var(--ease-out)"


def test_the_add_a_language_sheet_hides_no_toast_and_leaves_the_player_its_own_place() -> None:
    # A hidden toast could not be pressed for its Undo before it went; the player places its own.
    over_sheet = [
        (sel, decls)
        for _, sels, decls in rules("_ui_feedback.css")
        for sel in sels
        if "has-lang-sheet" in sel
    ]
    assert over_sheet
    for sel, decls in over_sheet:
        assert "display" not in decls and "visibility" not in decls, sel
        assert ":not(.has-player)" in sel.split()[0], sel


def test_a_download_s_fill_shows_in_high_contrast() -> None:
    for part in ("::-webkit-progress-value", "::-moz-progress-bar"):
        assert "Highlight" in _of(".dl-state__fill" + part, "(forced-colors: active)")


def test_a_downloading_pill_keeps_its_outline_in_high_contrast() -> None:
    assert "1px solid CanvasText" in _of(".dl-state--downloading", "(forced-colors: active)")


def test_an_evicted_title_s_picture_is_drained_and_its_colour_rises_from_the_foot() -> None:
    assert "grayscale(1)" in _of(".ttl__hero.is-evicted > .ttl__art:not(.ttl__again)")
    back = _of(".ttl__hero.is-back > .ttl__fill:not(.ttl__again)")
    assert back and "grayscale" not in back
    copy = _of(".ttl__hero > .ttl__again.ttl__art")
    assert "var(--ttl-got)" in copy and "mask-composite: intersect" in copy


def test_with_reduced_motion_the_colour_comes_back_at_once() -> None:
    assert "--ttl-got" not in _of(".ttl__hero.is-evicted")
    assert "--ttl-got" not in _of(".ttl__hero.is-evicted", "prefers-reduced-motion: reduce")
    assert "--ttl-got" in _of(".ttl__hero.is-evicted", "prefers-reduced-motion: no-preference")


def test_an_evicted_season_is_drained_until_it_is_ticked() -> None:
    drained = _of('.season-chip.is-evicted:not([aria-checked="true"])')
    assert "background: transparent" in drained
    assert "border-color: var(--hair-strong)" in drained


def test_a_seasons_rows_stand_in_a_block_with_their_gap_not_in_a_flex_column() -> None:
    # WebKit lays every item of a flex column out twice: a jump into a long season drew its
    # hundred rows in twice the time.
    assert "display:" not in _of(".ttl .watch-episodes")
    assert "margin-top: 4px" in _of(".ttl .watch-eprow + .watch-eprow")
