"""The remote's card on a laptop window the browser's bar has made short."""

import re

from tests.unit.web._css import px, style, text
from tests.unit.web.test_watch_css import SHEET, _of

REMOTE = SHEET.parent / "_tv_remote.css"


def test_a_wide_but_short_window_gets_a_strip_of_picture_so_every_control_is_in_view() -> None:
    rule = _of(".tv-rem__hero", "(min-width: 700px) and (max-height: 765px)", REMOTE)
    wide, high = (float(n) for n in re.search(r"aspect-ratio:\s*(\d+)\s*/\s*(\d+)", rule).groups())
    # The card is 750px tall at 2:1 and a 1366x628 window has room for about 610px of it.
    assert wide / high >= 4


def test_a_graph_s_hover_card_is_not_cut_off_by_the_box_of_a_short_graph() -> None:
    rule = _of(".act-chart--stack", None, SHEET.parent / "_watch_activity.css")
    assert "overflow: visible" in rule
    assert "clip-path: inset(-" in rule  # only the sides stay clipped, for the sliding line


def test_the_remote_s_small_action_button_has_a_hit_area_of_a_finger() -> None:
    button = _of(".tv-rem__act", None, REMOTE)
    area = _of(".tv-rem__act::after", None, REMOTE)
    height = int(re.search(r"min-height:\s*(\d+)px", button).group(1))
    reach = int(re.search(r"inset:\s*-(\d+)px", area).group(1))
    assert height + 2 * reach >= 44


def test_the_slow_connection_dot_is_the_colour_of_the_words_beside_it() -> None:
    assert "var(--g-warning-text)" in _of(".tv-dot.is-warn", None, REMOTE)
    assert "var(--g-warning-text)" in _of(".tv-rem__say.is-warn", None, REMOTE)


def test_the_small_bar_s_focus_ring_stands_clear_of_its_words_where_the_picture_is_hidden() -> None:
    side = "(max-height: 520px)"
    assert style(".tv-mini__pic", "_tv_remote.css", side)["display"] == "none"
    ring = style(".tv-mini__open:focus-visible", "_tv_remote.css")
    room = px(style(".tv-mini__open", "_tv_remote.css", side)["padding-inline"])
    assert room - px(ring["outline-offset"]) >= 6


def test_the_remote_on_a_phone_on_its_side_is_a_solid_sheet_as_it_is_upright() -> None:
    # Where a browser draws the glass without its blur, the page's words would read through it.
    glass = style(".tv-rem__glass", "_tv_remote.css", "(max-height: 500px) and (pointer: coarse)")
    assert glass["background"] == "rgb(var(--g-tint))"
    assert glass["backdrop-filter"] == glass["-webkit-backdrop-filter"] == "none"


def test_the_line_that_asks_whom_it_is_watched_with_takes_the_lines_place_and_no_more() -> None:
    line, asks = style(".tv-rem__say", "_tv_remote.css"), style(".tv-rem__with", "_tv_remote.css")
    # Both lie in one cell of the same height, so the card does not move as one gives way.
    assert style(".tv-rem__mid", "_tv_remote.css")["display"] == "grid"
    assert style(".tv-rem__mid > *", "_tv_remote.css")["grid-area"] == "1 / 1"
    assert asks["min-height"] == line["min-height"] and asks["padding"] == line["padding"]
    # Two lines of its words fit that height, and several people scroll on one line.
    words = 2 * px(asks["font-size"]) * float(asks["line-height"])
    assert words + px(asks["padding"].split()[0]) <= px(asks["min-height"])
    # More words than that are cut, so that no name makes it taller.
    said = style(".tv-rem__with > span", "_tv_remote.css")
    assert (said["-webkit-line-clamp"], said["overflow"]) == ("2", "hidden")
    assert style(".tv-rem__with.is-many", "_tv_remote.css")["overflow-x"] == "auto"
    assert style(".tv-rem__with.is-many > *", "_tv_remote.css")["flex"] == "none"


def test_a_person_s_button_on_the_remote_has_a_hit_area_of_a_finger() -> None:
    button = style(".tv-rem__who", "_tv_remote.css")
    reach = style(".tv-rem__who::after", "_tv_remote.css")["inset"].split()[0]
    assert px(button["height"]) + 2 * abs(px(reach)) >= 44
    # That reach is over the seek row's, drawn after it, while the line shows.
    assert style(".tv-rem__mid.has-with", "_tv_remote.css")["z-index"] == "1"
    # One button gives way to the words beside it only once they are down to a word a line.
    words = style(".tv-rem__with:not(.is-many) > span", "_tv_remote.css")
    one = style(".tv-rem__with:not(.is-many) > .tv-rem__who", "_tv_remote.css")
    assert (words["flex"], words["min-width"]) == ("0 1000 auto", "min-content")
    assert (one["flex"], one["min-width"]) == ("0 1 auto", "0")
    # "Me too" is never the one cut.
    me = style(".tv-rem__with:not(.is-many) > .tv-rem__who.is-me", "_tv_remote.css")
    assert me["flex"] == "none"
    # Among several, a long name is cut so that the next person shows.
    many = style(".tv-rem__with.is-many .tv-rem__who > [data-with-name]", "_tv_remote.css")
    assert many["max-width"] == "11ch"


def test_whose_it_is_stays_on_the_titles_one_line_and_what_it_is_gives_way() -> None:
    line = style(".tv-rem__sub.has-tail", "_tv_remote.css")
    assert (line["display"], line["white-space"]) == ("flex", "pre")
    part = style(".tv-rem__sub.has-tail > span", "_tv_remote.css")
    assert (part["overflow"], part["text-overflow"]) == ("hidden", "ellipsis")
    # Whose it is stays whole until what it is is down to a few letters.
    assert style(".tv-rem__sub.has-tail > :first-child", "_tv_remote.css")["min-width"] == "4ch"
    whose = style(".tv-rem__sub.has-tail > :last-child", "_tv_remote.css")
    assert (whose["flex"], whose["max-width"]) == ("none", "calc(100% - 4ch)")


def test_how_many_more_on_a_poster_is_never_what_a_long_name_cuts() -> None:
    assert style(".watch-card__with-more", "_watch.css")["flex"] == "none"
    name = style(".watch-card__with-name", "_watch.css")
    assert (name["overflow"], name["text-overflow"]) == ("hidden", "ellipsis")
    said = style(".watch-banner__with > span", "_watch.css")
    assert (said["overflow"], said["text-overflow"]) == ("hidden", "ellipsis")
    # A name is as its person wrote it, not in the label's capitals.
    assert style(".watch-banner__with", "_watch.css")["text-transform"] == "none"


def test_what_says_whom_it_is_watched_with_is_of_the_apps_glass() -> None:
    # Over a poster: a lit top edge over the glass's own edge, as the bar's islands and the menus have.
    card = style(".watch-card__with", "_watch.css")
    assert card["border"] == "1px solid var(--g-edge)"
    assert card["border-top-color"] == "var(--g-lit)"
    assert card["box-shadow"] == "var(--g-inset)"
    assert card["background"] == "var(--g-thin)"
    assert card["backdrop-filter"] == card["-webkit-backdrop-filter"] == "var(--g-filter)"
    # On the TV, which scrolls its cards, the tint and the edge with no blur.
    rows = (SHEET.parent / "tv-rows.css").read_text(encoding="utf-8")
    edged = r"@supports \(--a: 0\) \{\s*\.tvc-with \{[^}]*border-top-color: var\(--g-lit\)"
    assert re.search(edged, rows)


def test_a_person_s_button_is_a_veil_on_the_cards_glass_as_its_other_buttons_are() -> None:
    """On glass a control is a veil with no edge of its own: glass is not laid on glass."""
    button = style(".tv-rem__who", "_tv_remote.css")
    others = style(".tv-rem__round", "_tv_remote.css", media=())
    assert button["background"] == others["background"] == "var(--g-s3)"
    assert not {"border", "border-top-color", "box-shadow", "backdrop-filter"} & set(button)
    assert button["border-radius"] == "var(--r-pill)"
    hover = "(hover: hover)"
    lit = style(".tv-rem__who:hover", "_tv_remote.css", media=hover)["background"]
    assert lit == style(".tv-rem__round:hover", "_tv_remote.css", media=hover)["background"]
    # Pressed it gives as the card's pill does, and ticked it is tinted as a picked row of its sheets.
    gives = style(".tv-rem__who:active", "_tv_remote.css", media=())["transform"]
    assert gives == style(".tv-rem__chip:active", "_tv_remote.css", media=())["transform"]
    ticked = style('.tv-rem__who[aria-pressed="true"]', "_tv_remote.css", media=())
    picked = style('.tv-po .player-menu-item[aria-checked="true"]', "_tv_remote.css")
    assert ticked["background"] == picked["background"] == "var(--rgba-accent-bg)"
    assert ticked["color"] == "var(--accent-text)"


def test_a_person_s_tick_is_the_tick_of_an_episodes_row() -> None:
    """One tick in the app: a ring, tinted as it fills, and a check that writes itself in."""
    theirs = style('.mk-ep[aria-pressed="true"] .mk-ep__ring', "_watch_detail.css")
    ring = style('.tv-rem__who[aria-pressed="true"] > .tv-rem__tick', "_tv_remote.css", media=())
    assert {k: ring[k] for k in ("background", "border-color", "color")} == theirs
    drawn = style(".mk-check", "_watch.css")
    check = style(".tv-rem__check", "_tv_remote.css", media=())
    for dash in ("stroke-dasharray", "stroke-dashoffset"):
        assert check[dash] == drawn[dash]
    assert check["transition"].startswith("stroke-dashoffset var(--dur) var(--ease-out)")
    on = style('.tv-rem__who[aria-pressed="true"] .tv-rem__check', "_tv_remote.css")
    assert (on["stroke-dashoffset"], on["opacity"]) == ("0", "1")
    # Unticked it fades as it is undrawn: its first dot would otherwise stand in the ring.
    assert check["opacity"] == "0" and "opacity var(--dur-fast)" in check["transition"]
    # The ring gives as a mark does, by keyframes of its own: watch/marks.js takes whatever ends
    # mk-pop for one of its marks, and would throw on this one.
    pops = style(
        '.tv-rem__who.is-live[aria-pressed="true"] > .tv-rem__tick', "_tv_remote.css", media=()
    )
    assert pops["animation"].startswith("tv-give ")
    assert "mk-pop" not in text("_tv_remote.css")
    assert "@keyframes tv-give {" in text("_tv_remote.css")


def test_a_face_on_the_remote_is_the_apps_avatar_sized_to_its_place() -> None:
    assert px(style(".tv-rem__who > .avatar", "_tv_remote.css")["width"]) == 26
    face = style(".tv-rem__round--who > .avatar", "_tv_remote.css", media=())
    assert (face["position"], face["width"], face["height"]) == ("absolute", "30px", "30px")
    # Ringed while what it opens is open, as the profile button's is: as thick, as far from the
    # face and as white. It is drawn on the face, so comes and goes with it; on the card an
    # outline is the keyboard's ring.
    theirs = style(".avatar", "_nav.css")
    thick, gap = px(theirs["outline"].split()[0]), px(theirs["outline-offset"])
    ring = style(".tv-rem__round--who > .avatar::after", "_tv_remote.css")
    assert ring["border"] == f"{thick:g}px solid var(--t1)"
    assert px(ring["inset"]) == -(gap + thick)
    assert (ring["opacity"], ring["pointer-events"]) == ("0", "none")
    shown = '.tv-rem__round--who[aria-expanded="true"] > .avatar::after'
    assert style(shown, "_tv_remote.css")["opacity"] == "1"
    lit = style('.profile-btn[aria-expanded="true"] .avatar', "_nav.css")["outline-color"]
    assert lit == "var(--t1)"
    # It comes on the card's spring, and the last one goes in the time tv-remote.js waits (LEAVE_MS).
    assert face["animation"] == "tv-pop var(--dur-slow) var(--rem-spring)"
    goes = style(".tv-rem__round--who > .avatar.is-leaving", "_tv_remote.css")["animation"]
    assert goes == "tv-pop-out var(--dur-fast) var(--ease-out) forwards"
    # The icon it stands for comes back as it goes, not after.
    hidden = ".tv-rem__round--who:has(> .avatar:not(.is-leaving)) > .ico"
    assert style(hidden, "_tv_remote.css", media=())["opacity"] == "0"


def test_the_line_comes_on_the_cards_spring_its_words_first() -> None:
    comes = style(".tv-rem__with > *", "_tv_remote.css", media=())["animation"]
    assert comes == "tv-rise var(--dur-slow) var(--rem-spring) backwards"
    assert comes.startswith(style(".tv-rem__skip", "_tv_remote.css", media=())["animation"])
    moving = "(prefers-reduced-motion: no-preference)"
    steps = [
        px(
            style(f".tv-rem__with > :nth-child({n})", "_tv_remote.css", media=moving)[
                "animation-delay"
            ][:-2]
            + "px"
        )
        for n in ("2", "3", "n + 4")
    ]
    assert steps == sorted(steps) and steps[0] > 0 and steps[-1] <= 120
    # The whole of it goes at once, in the time tv-remote.js waits.
    goes = style(".tv-rem__with.is-leaving", "_tv_remote.css")["animation"]
    assert goes == "tv-sink var(--dur-fast) var(--ease-out) forwards"


def test_the_words_the_line_said_are_laid_over_it_in_its_own_type() -> None:
    line, was = (
        style(".tv-rem__with", "_tv_remote.css", media=()),
        style(".tv-rem__was", "_tv_remote.css"),
    )
    for same in ("font-size", "line-height", "color"):
        assert was[same] == line[same]
    assert (was["position"], was["white-space"], was["pointer-events"]) == (
        "absolute",
        "nowrap",
        "none",
    )
    assert style(".tv-rem__mid", "_tv_remote.css", media=())["position"] == "relative"


def test_less_motion_stills_the_tick_and_the_press_of_a_person_s_button() -> None:
    still = "(prefers-reduced-motion: reduce)"
    ring = '.tv-rem__who.is-live[aria-pressed="true"] > .tv-rem__tick'
    assert "animation: none" in _of(ring, still, REMOTE)
    assert "transition: none" in _of(".tv-rem__check", still, REMOTE)
    assert _of(".tv-rem__who:active", still, REMOTE).count("transform: none") == 1
    # What came by moving comes by fading, each part of the line at once.
    for part in (
        ".tv-rem__with > *",
        ".tv-rem__round--who > .avatar",
        ".tv-rem__who > .avatar.is-new",
    ):
        assert "animation: tv-fade var(--dur-fast)" in _of(part, still, REMOTE)


def test_a_tick_shows_where_the_system_draws_the_colours() -> None:
    forced = style(
        '.tv-rem__who[aria-pressed="true"] > .tv-rem__tick',
        "_tv_remote.css",
        media="(forced-colors: active)",
    )
    assert forced["forced-color-adjust"] == "none"
    assert (forced["background"], forced["color"]) == ("Highlight", "HighlightText")
