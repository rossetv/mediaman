"""Glass: one material named once in the tokens, drawn by the top bar's islands, the profile menu,
toasts, the pane over Watch and the keep menu, the sign-in card and the pages that
stand in it, and a download page's bar and episodes, legible over a white page, and solid wherever glass
cannot or should not be drawn."""

from __future__ import annotations

import math
import re

import pytest

from tests.unit.web._css import (
    CSS_DIR,
    _top_level,
    at_default,
    contrast,
    medias,
    px,
    rgb,
    rules,
    style,
    token,
)

NAV = "_nav.css"
TOASTS = "_ui_feedback.css"
YOU = "_you.css"
KEPT = "_panel_kept.css"
ACTIVITY = "_panel_activity.css"
PROFILE = "_panel_profile.css"
TILES = "_panel_tiles.css"
DISK = "_panel_disk.css"
METER = "_watch_meter.css"
SETTINGS = "_settings_pg.css"
PANELS = "_settings_pg_panels.css"
KEEP = "_watch.css"
PHONE = "(max-width: 699.98px)"
PARTS = "_panel_parts.css"
LOGIN = "_login.css"
SHARE = "_share.css"
DL_PAGE = "_download_page.css"
GRID = "_watch_grid.css"
NO_BLUR = "@supports not"
PANEL_SHEETS = sorted(p.name for p in CSS_DIR.glob("_panel_*.css"))
WHITE = (255.0, 255.0, 255.0)
BLACK = (0.0, 0.0, 0.0)

# Each surface, the sheet that draws it, and the custom properties it draws its glass with.
SURFACES = [
    (".profile-panel", NAV, "background"),
    (".ui-toast", TOASTS, "background-color"),
    (".you__panel::before", YOU, "background"),
    (".watch-keep-menu", KEEP, "background"),
    (".login-card", LOGIN, "background"),
    (".share-bar .btn", SHARE, "background"),
]
# What sits on the glass of each surface: what its words, fills and blue and red words resolve to.
ON_GLASS = [
    (".nav-end", NAV),
    (".nav-back", NAV),
    (".nav-glass .watch-search", NAV),
    (".profile-panel", NAV),
    (".ui-toast", TOASTS),
    (".you__panel", YOU),
    (".watch-keep-menu", KEEP),
    (".login-card", LOGIN),
]
WORDS = ("--t2", "--t3", "--t4", "--accent-text", "--danger-text")


def _root(where: str = "") -> dict[str, str]:
    """What :root declares in the tokens sheet, inside the at-rule holding *where* (outside all
    at-rules when empty), later winning."""
    merged: dict[str, str] = {}
    for at, selectors, decls in rules("_tokens.css"):
        if ":root" in selectors and (any(where in a for a in at) if where else not at):
            merged.update(decls)
    return merged


def _glass_over(page: tuple[float, ...], tint_alpha: float, filtered: bool) -> tuple[float, ...]:
    """The colour of the glass over a flat *page*: the filter's brightness, then the tint."""
    bright = 1.0
    if filtered:
        bright = float(re.search(r"brightness\(([\d.]+)\)", token("--g-filter"))[1])
    tint = rgb(token("--g-tint"))
    return tuple(
        tint_alpha * t + (1 - tint_alpha) * p * bright for t, p in zip(tint, page, strict=True)
    )


def _on(colour: str, under: tuple[float, ...]) -> tuple[float, ...]:
    *channels, alpha = (*rgb(colour), 1.0)[:4]
    return tuple(alpha * c + (1 - alpha) * u for c, u in zip(channels, under, strict=True))


def _resolve(value: str) -> str:
    found = re.fullmatch(r"var\((--[\w-]+)\)", value.strip())
    return token(found[1]) if found else value


def _colour(value: str, scope: dict[str, str]) -> tuple[float, float, float, float]:
    """*value* as straight RGBA, its custom properties taken from *scope* before the tokens, and
    color-mix() mixed as a browser does in srgb (premultiplied)."""
    value = re.sub(
        r"var\((--[\w-]+)\)", lambda m: scope.get(m[1]) or token(m[1]), value.strip(), count=1
    )
    if "var(" in value:
        return _colour(value, scope)
    if value == "transparent":
        return (0.0, 0.0, 0.0, 0.0)
    if value.startswith("color-mix("):
        _, *parts = _top_level(value[len("color-mix(") : -1], ",")
        mixed = []
        for part in parts:
            found = re.fullmatch(r"(.+?)(?:\s+([\d.]+)%)?", part.strip())
            mixed.append((_colour(found[1], scope), found[2] and float(found[2]) / 100))
        (a, pa), (b, pb) = mixed
        pa = 1 - pb if pa is None and pb is not None else 0.5 if pa is None else pa
        pb = 1 - pa if pb is None else pb
        alpha = pa * a[3] + pb * b[3]
        channels = (
            (pa * a[3] * x + pb * b[3] * y) / alpha if alpha else 0.0
            for x, y in zip(a[:3], b[:3], strict=True)
        )
        return (*channels, alpha)
    r, g, b, *alpha = rgb(value)
    return (r, g, b, alpha[0] if alpha else 1.0)


def _over(colour: tuple[float, ...], under: tuple[float, ...]) -> tuple[float, ...]:
    return tuple(
        colour[3] * c + (1 - colour[3]) * u for c, u in zip(colour[:3], under, strict=True)
    )


def test_the_bar_s_islands_are_glass_of_the_thin_weight() -> None:
    bar = style(".nav-glass", NAV)
    assert bar["--isle"] == "var(--g-thin)"
    assert bar["--isle-blur"] == "var(--g-filter)"
    assert bar["--isle-edge"] == "var(--g-edge)" and bar["--isle-lit"] == "var(--g-lit)"
    for island in (".nav-back", ".nav-end"):
        drawn = style(island, NAV)
        assert drawn["background"] == "var(--isle)"
        assert drawn["backdrop-filter"] == drawn["-webkit-backdrop-filter"] == "var(--isle-blur)"


@pytest.mark.parametrize(
    ("island", "sheet"),
    [
        (".nav-back", NAV),
        (".nav-end", NAV),
        (".nav-glass .brand::before", NAV),
        (".wbar .watch-search::before", "_watch_search.css"),
    ],
)
def test_each_island_catches_the_light_along_its_top_edge(island: str, sheet: str) -> None:
    scope = style(".nav-glass", NAV)
    drawn = style(island, sheet)
    top = _colour(drawn["border-top-color"], scope)
    edge = _colour(drawn["border"].split(" ", 2)[2], scope)
    assert top[3] > edge[3], island


def test_the_search_field_s_glass_takes_the_same_light_as_the_other_islands() -> None:
    lit = style(".nav-glass.wbar .watch-search::before", NAV)["box-shadow"]
    assert lit == style(".nav-end", NAV)["box-shadow"] == style(".profile-panel", NAV)["box-shadow"]


def _glass_parents() -> set[str]:
    """The last class of each element whose ::before is the glass it is drawn on."""
    return {
        re.findall(r"\.[\w-]+", sel.removesuffix("::before"))[-1]
        for sheet in (NAV, "_watch_search.css")
        for _, sels, decls in rules(sheet)
        if "backdrop-filter" in decls
        for sel in sels
        if sel.endswith("::before")
    }


def test_signing_in_and_out_never_fades_an_element_whose_glass_is_its_before() -> None:
    # Glass under a fading parent sees none of the page while it fades: the fade goes on the
    # glass and on what lies on it, and the parent only moves.
    css = re.sub(r"/\*.*?\*/", "", (CSS_DIR / NAV).read_text(encoding="utf-8"), flags=re.S)
    frames = dict(re.findall(r"@keyframes ([\w-]+) \{(.*?)\}\n", css))
    parents = _glass_parents()
    assert ".watch-search" in parents
    checked = 0
    for _, sels, decls in rules(NAV):
        for sel in sels:
            last = re.findall(r"\.[\w-]+|::?[\w-]+|>\s*\*", sel)
            if (
                not sel.startswith(("html.is-arriving", "html.is-leaving"))
                or "animation" not in decls
            ):
                continue
            if last and last[-1] in parents:
                checked += 1
                for name in re.findall(r"\bmm-[\w-]+", decls["animation"]):
                    assert "opacity" not in frames[name], (sel, name)
    assert checked


GLASS_FILLS = ("var(--g-thin)", "var(--g-regular)", "rgb(var(--g-tint) / max(.94, var(--g-a)))")


def _pane_glass(value: str) -> str:
    """The Profile pane's glass where *value* names it: thicker at the top, over one of the glass fills."""
    if value != "var(--you-glass)":
        return value
    glass = style(".you", YOU)["--you-glass"]
    top, _, base = glass.rpartition("), ")
    assert top.startswith("linear-gradient(") and "var(--g-thick)" in top, glass
    return base


@pytest.mark.parametrize(("selector", "sheet", "fill"), SURFACES)
def test_a_menu_and_a_toast_are_glass_with_the_same_filter_in_every_engine(
    selector: str, sheet: str, fill: str
) -> None:
    drawn = style(selector, sheet)
    assert _pane_glass(drawn[fill]) in GLASS_FILLS
    # Safari reads only the prefixed one; a different value would be another material there.
    assert drawn["backdrop-filter"] == drawn["-webkit-backdrop-filter"] == "var(--g-filter)"
    assert drawn["border-top-color"] == "var(--g-lit)"


def test_a_toast_is_solid_enough_to_read_over_any_page_in_both_themes() -> None:
    fill = style(".ui-toast", TOASTS)["background-color"]
    assert fill == "rgb(var(--g-tint) / max(.94, var(--g-a)))"
    # Over white and over black the words keep their contrast at the tint's own weight.
    for page in (WHITE, BLACK):
        glass = _glass_over(page, 0.94, filtered=True)
        assert contrast(_on(_resolve(style(".ui-toast", TOASTS)["color"]), glass), glass) >= 4.5


def test_the_glass_weights_share_one_tint_and_no_text_weight_is_thinner_than_52() -> None:
    for weight in ("--g-thin", "--g-regular"):
        assert re.fullmatch(r"rgb\(var\(--g-tint\) / var\(--g-a\)\)", token(weight)), weight
    assert float(token("--g-a")) >= 0.52


@pytest.mark.parametrize(
    "words", ["#fff", "--g-t2", "--g-t3", "--g-accent-text", "--g-danger-text"]
)
def test_words_on_glass_keep_4_5_to_1_over_a_white_page(words: str) -> None:
    colour = words if words.startswith("#") else token(words)
    glass = _glass_over(WHITE, float(token("--g-a")), filtered=True)
    assert contrast(_on(colour, glass), glass) >= 4.5
    # Where nothing halves the page behind, the tint alone holds them.
    solid = _glass_over(WHITE, float(_root(NO_BLUR)["--g-a"]), filtered=False)
    assert contrast(_on(colour, solid), solid) >= 4.5


@pytest.mark.parametrize(("selector", "sheet"), ON_GLASS)
def test_every_word_on_a_glass_surface_takes_a_colour_lifted_for_glass(
    selector: str, sheet: str
) -> None:
    declared = style(selector, sheet)
    glass = _glass_over(WHITE, float(token("--g-a")), filtered=True)
    for name in WORDS:
        assert name in declared, f"{selector} leaves {name} at its colour for solid grey"
        assert contrast(_on(_resolve(declared[name]), glass), glass) >= 4.5, (selector, name)
    # A fill inside glass is a veil of it, never the solid grey that would hide it.
    assert declared["--s3"] == "var(--g-s3)"


# Every control with words on glass: the sheet that draws it, the classes it takes its look from,
# the rule that sets what its glass resolves to, and whether its state's fill takes the place of
# its glass's tint (its own island) or lies over it.
CONTROLS = [
    (".ui-toast__action", TOASTS, (".ui-toast__action",), ".ui-toast", False),
    (".nav-back", NAV, (".nav-back",), ".nav-back", True),
    (".nav-noscript", NAV, (".nav-noscript",), ".nav-noscript", True),
    (".profile-btn", NAV, (".profile-btn",), ".nav-end", False),
    (".profile-item", NAV, (".profile-item",), ".profile-panel", False),
    (
        ".profile-item--danger",
        NAV,
        (".profile-item", ".profile-item--danger"),
        ".profile-panel",
        False,
    ),
    (".profile-close", NAV, (".profile-close",), ".profile-panel", False),
    (".nav-glass .brand", NAV, (".brand", ".nav-glass .brand"), ".nav-glass", False),
]
STATE = r"(?::hover|:active|:focus-visible|\[aria-current\]|\[aria-expanded=\"true\"\])"


def _weight(selector: str) -> int:
    return len(re.findall(r"(?<!:)[.:\[]", selector))


def _states(control: str, sheet: str) -> list[str]:
    """The state suffixes *control* is drawn in, rest ("") first."""
    found = {
        sel[len(control) :]
        for _, sels, _ in rules(sheet)
        for sel in sels
        if re.fullmatch(re.escape(control) + STATE + "+", sel)
    }
    return ["", *sorted(found)]


def _in_state(bases: tuple[str, ...], state: str, sheet: str, part: str = "") -> dict[str, str]:
    """What the rules for *bases* and *bases* in each piece of *state* declare for the element (or
    its *part*, as "::before"), in every condition but the ones that turn glass solid."""
    pieces = re.findall(STATE, state)
    wanted = {b + p + part for b in bases for p in ["", *pieces]}
    hits = [
        (_weight(sel), i, decls)
        for i, (where, sels, decls) in enumerate(rules(sheet))
        if not any("forced-colors" in w or "prefers-" in w for w in where)
        for sel in sels
        if sel in wanted
    ]
    merged: dict[str, str] = {}
    for _, _, decls in sorted(hits, key=lambda h: h[:2]):
        merged.update(decls)
    return merged


@pytest.mark.parametrize(("control", "sheet", "bases", "surface", "own_island"), CONTROLS)
def test_a_control_s_words_on_glass_keep_4_5_to_1_over_a_white_page_in_every_state(
    control: str, sheet: str, bases: tuple[str, ...], surface: str, own_island: bool
) -> None:
    scope = {**style(".nav-glass", NAV), **style(surface, sheet)}
    filtered = _glass_over(WHITE, 0.0, filtered=True)
    glass = _glass_over(WHITE, float(token("--g-a")), filtered=True)
    states = _states(control, sheet)
    assert len(states) > 1, f"{control} has no state to check"
    for state in states:
        drawn = _in_state(bases, state, sheet)
        fill = drawn.get("background-color") or drawn.get("background")
        lit = _in_state(bases, state, sheet, "::before")
        if lit.get("opacity") == "1":
            fill = style(bases[-1] + "::before", sheet)["background"]
        under = glass
        if fill and fill != "var(--isle)":
            under = _over(_colour(fill, scope), filtered if own_island else glass)
        words = _over(_colour(drawn.get("color", "var(--t1)"), scope), under)
        assert contrast(words, under) >= 4.5, (control + state, round(contrast(words, under), 2))


def test_the_name_s_blue_on_its_island_keeps_3_to_1_and_is_the_brand_s_blue() -> None:
    # A logo's mark is a graphic: 3:1 over the worst page under the glass, a white one.
    blue = _colour(style(".nav-glass .brand .wm-man", NAV)["stroke"], {})
    glass = _glass_over(WHITE, float(token("--g-a")), filtered=True)
    assert contrast(_over(blue, glass), glass) >= 3
    # The blue the name is drawn in elsewhere, not a pale one of its own.
    brand = rgb(token("--accent"))
    assert all(abs(c - b) <= 20 for c, b in zip(blue[:3], brand, strict=True)), blue


def test_the_name_is_on_its_island_s_glass_before_the_page_moves_under_it() -> None:
    # A white page or a pale poster under the bar at the top would take the name's white, so no
    # rule but the one that draws the island may touch its glass, however it is spelled.
    glass_keys = {
        "background",
        "backdrop-filter",
        "-webkit-backdrop-filter",
        "opacity",
        "visibility",
        "display",
        "filter",
        "content",
        "mask",
        "clip-path",
    }
    for where, sels, decls in rules(NAV):
        if any("forced-colors" in w for w in where) or not any("brand" in s for s in sels):
            continue
        assert not {k for k in decls if k.startswith("--isle")}, (where, sels)
        if any("::before" in s for s in sels) and sels != [".nav-glass .brand::before"]:
            assert not glass_keys & set(decls), (where, sels)
    assert style(".nav-glass .brand::before", NAV)["background"] == "var(--isle)"
    assert style(".nav-glass .brand::before", NAV)["backdrop-filter"] == "var(--isle-blur)"
    # At rest it keeps its rim, like the islands beside it; only the shadow waits for the page.
    rest = style(".nav-glass:not(.is-scrolled) .brand::before", NAV)
    assert rest == {"box-shadow": "var(--g-inset)"}, rest


def test_the_name_s_blue_is_the_brand_s_blue_in_every_rule_that_colours_it() -> None:
    # The bar, the sign-in card and a shared link's bar draw one blue, though the card lifts
    # --accent for its glass: the blue is mixed at the root, from the brand's own.
    assert _root()["--wordmark-blue"] == "color-mix(in srgb, var(--accent) 60%, var(--accent-hi))"
    strokes = [
        decls["stroke"]
        for where, sels, decls in rules(NAV)
        if "stroke" in decls and any(".wm-man" in s for s in sels)
    ]
    assert strokes == ["var(--wordmark-blue)"]
    # A name drawn from the sprite takes only what it inherits: its --accent, which .wm-man draws in.
    assert style(".wm-man", "_base.css")["stroke"] == "var(--accent)"
    for selector, sheet in ((".login-brand .wordmark", LOGIN), (".share-bar .wordmark", SHARE)):
        assert style(selector, sheet)["--accent"] == "var(--wordmark-blue)", selector


@pytest.mark.parametrize("variant", [".ui-toast--success", ".ui-toast--error", ".ui-toast--info"])
def test_a_toast_s_colour_is_a_wash_over_its_glass_and_never_covers_the_tint(variant: str) -> None:
    drawn = style(variant, TOASTS)
    assert "background" not in drawn and "background-color" not in drawn, drawn
    # The wash fades out into the glass, so the tint holds the words after its start.
    assert (
        _colour(
            _top_level(drawn["background-image"][len("linear-gradient(") : -1], ",")[-1].split()[0],
            {},
        )[3]
        == 0
    )


@pytest.mark.parametrize(
    "where", [NO_BLUR, "(prefers-reduced-transparency: reduce)", "(prefers-contrast: more)"]
)
def test_where_glass_cannot_or_should_not_be_drawn_it_is_solid(where: str) -> None:
    solid = _root(where)
    assert solid["--g-filter"] == "none"
    for alpha in ("--g-a", "--g-a-thick", "--g-a-player", "--g-a-player-hover"):
        assert float(solid[alpha]) >= 0.94, (where, alpha)


def test_in_forced_colours_glass_is_a_system_coloured_box() -> None:
    forced = _root("(forced-colors: active)")
    assert forced["--g-filter"] == "none"
    for weight in ("--g-thin", "--g-regular", "--g-thick", "--g-player"):
        assert forced[weight] == "Canvas", weight
    assert forced["--g-edge"] == forced["--g-lit"] == "CanvasText"


def test_a_phone_blurs_less_from_where_its_menu_becomes_a_phone_sheet() -> None:
    (phone,) = medias(":root", "_tokens.css", "--g-blur")
    assert phone == medias(".profile-menu[open]", NAV, "background-color", "--g-dim")[0]
    assert float(_root(phone[0])["--g-blur"].removesuffix("px")) < float(
        token("--g-blur").removesuffix("px")
    )
    assert "var(--g-blur)" in token("--g-filter")


def test_the_phone_profile_sheet_dims_the_page_without_a_third_layer_of_glass() -> None:
    for state in (".profile-menu", ".profile-menu[open]"):
        veil = style(state, NAV, "(max-width: 699.98px)")
        assert "backdrop-filter" not in veil and "-webkit-backdrop-filter" not in veil, state
    assert style(".profile-menu[open]", NAV, "(max-width: 699.98px)")["background-color"] == (
        "var(--g-dim)"
    )


def test_the_menu_fades_its_glass_panel_and_not_a_parent_that_would_cut_it_off() -> None:
    # Glass under a parent with opacity below 1 sees none of the page while it fades.
    for state in (".profile-menu", ".profile-menu[open]"):
        assert "opacity" not in style(state, NAV), state
        assert "opacity" not in style(state, NAV, "(max-width: 699.98px)"), state
    assert style(".profile-panel", NAV)["opacity"] == "0"
    assert style(".profile-menu[open] .profile-panel", NAV)["opacity"] == "1"


def test_the_search_s_leaving_hint_is_not_left_drawn_over_the_new_one() -> None:
    # Seen only through its fade (watch/search.js): where the fade does not run, it is hidden.
    assert style(".nav-glass .watch-search__ph.is-old", NAV)["opacity"] == "0"


def test_the_search_s_new_hint_starts_as_the_old_one_all_but_goes_and_soon() -> None:
    js = (CSS_DIR.parent / "js" / "watch" / "search.js").read_text(encoding="utf-8")
    out = int(re.search(r"HINT_OUT_MS = (\d+);", js)[1])
    delay = int(re.search(r"HINT_IN_DELAY_MS = (\d+);", js)[1])
    # Eased out, the old words are all but gone by halfway through their fade: the new ones start
    # no sooner, so the two are never drawn together, and no later than 100 ms, so the field is
    # never empty for long.
    assert out / 2 <= delay <= 100


def test_a_pointer_over_the_way_back_lights_its_glass_and_keeps_the_tint_under_its_word() -> None:
    lit = style(".nav-back:hover", NAV, "(hover: hover)")
    assert lit["background-color"].startswith("color-mix(in srgb, var(--isle),"), lit


def _side_glass() -> tuple[float, ...]:
    """A side panel's glass over a white page, the page under the panel's veil."""
    return _glass_over(_on(token("--g-veil"), WHITE), float(token("--g-a")), filtered=True)


def _fill(value: str) -> str:
    """A fill of the side panels, as their glass resolves it."""
    found = re.fullmatch(r"var\(--(s\d)\)", value.strip())
    assert found, value
    return token(f"--g-{found[1]}")


def test_the_pane_dims_the_page_with_a_plain_veil() -> None:
    drawn = style(".you__veil", YOU)
    assert drawn["background"] == "var(--g-veil)"
    # Blurred, it would be one more layer of glass under the pane's.
    assert "backdrop-filter" not in drawn and "-webkit-backdrop-filter" not in drawn


def test_the_pane_s_glass_is_a_layer_of_its_own_that_fades_and_the_pane_does_not() -> None:
    # Blur or a fade on the pane itself would leave every blur inside it (the History tools) nothing
    # of the page to show, and would make the pane the box its fixed menus are placed in.
    for state in (".you__panel", ".you.is-open .you__panel"):
        drawn = style(state, YOU)
        for prop in ("backdrop-filter", "-webkit-backdrop-filter", "opacity", "filter"):
            assert prop not in drawn, (state, prop)
    assert style(".you__panel::before", YOU)["opacity"] == "0"
    assert style(".you.is-open .you__panel::before", YOU)["opacity"] == "1"
    # On a phone the sheet slides in whole.
    assert style(".you__panel::before", YOU, PHONE)["opacity"] == "1"


def test_the_keep_menu_fades_its_own_glass() -> None:
    assert style(".watch-keep-menu", KEEP)["opacity"] == "0"
    assert style(".watch-keep-menu.is-open", KEEP)["opacity"] == "1"


def test_the_keep_menu_over_a_title_s_glass_is_solid() -> None:
    drawn = style("html.has-ttl .watch-keep-menu", KEEP)
    assert drawn["background"] in ("var(--g-solid)", "var(--g-opaque)")
    assert drawn.get("backdrop-filter", "none") == "none"


# What lights on a card of the pane's pages, and the words that lie on it then.
LIT = [
    ("#you .setg-pg :is(.yo-row, .gl-row):is(a, button)::before", PARTS, None),
    ("#you .setg-pg .intg-card-hd:hover", PARTS, "(hover: hover)"),
    ("#you .setg-pg .yo-pick-row:hover", PROFILE, "(hover: hover)"),
]


def _pane() -> tuple[float, ...]:
    """The pane's glass over a white page under its veil, with the near-solid coat the pane lays
    over it."""
    coat = "color-mix(in srgb, var(--g-opaque) 96%, transparent)"
    assert coat in style(".you", YOU)["--you-glass"]
    return _over(_colour(coat, {}), _side_glass())


def _of_panel(name: str) -> str:
    """A custom property the panel's pages set for themselves."""
    return style("html.has-you", PARTS)[name]


def _card() -> tuple[float, ...]:
    """A card of a panel's page at its lightest, the hardest ground for light words."""
    stops = re.findall(r"rgb\([^)]*\)", _of_panel("--glass"))
    return _over(max((_colour(s, {}) for s in stops), key=lambda c: c[3]), _pane())


@pytest.mark.parametrize(("selector", "sheet", "media"), LIT)
def test_a_row_lit_on_a_card_keeps_its_quiet_blue_and_red_words_over_a_white_page(
    selector: str, sheet: str, media: str | None
) -> None:
    lit = _over(_colour(style(selector, sheet, media)["background"], {}), _card())
    for words in ("--soft", "--blue-text", "--red-text"):
        assert contrast(_over(_colour(_of_panel(words), {}), lit), lit) >= 4.5, words


# A chip tinted with a see-through colour, on a panel's glass.
FLOORED = [
    (".setg-pg .glyph", PANELS),
    (".setg-pg .intg-card-hd .conn", PANELS),
    (".setg-pg .dt-head .dt-glyph", PANELS),
    (".setg-pg .usr-row .you-pill", PANELS),
]


@pytest.mark.parametrize(("chip", "sheet"), FLOORED)
def test_a_tinted_chip_on_a_panel_has_a_floor_under_its_tint(chip: str, sheet: str) -> None:
    assert style(chip, sheet)["background-image"] == "var(--g-chip-floor)"


@pytest.mark.parametrize("brand", ["plex", "mailgun", "email", "tmdb", "omdb"])
def test_a_service_s_letters_hold_on_the_lit_head_of_its_open_card(brand: str) -> None:
    letters = re.fullmatch(
        r"color-mix\(in srgb, var\((--[\w-]+)\) (\d+)%, var\(--t1\)\)",
        style(f".setg-pg .gy-{brand}", PANELS)["color"],
    )
    assert letters, brand
    share = int(letters[2]) / 100
    colour = tuple(
        share * c + (1 - share) * w
        for c, w in zip(rgb(token(letters[1])), rgb(token("--t1")), strict=True)
    )
    head = _fill(style(".setg-pg .intg-card-hd:hover", PANELS, "(hover: hover)")["background"])
    row = _on(head, _on(token("--g-s2"), _side_glass()))
    floor = _on(re.search(r"rgb\([^)]*\)", token("--g-chip-floor"))[0], row)
    chip = _on(token(f"--brand-{brand}-bg"), floor)
    assert contrast(colour, chip) >= 4.5


@pytest.mark.parametrize("sheet", [YOU, SETTINGS, PANELS, METER, *PANEL_SHEETS])
def test_no_word_or_tick_in_the_side_panels_is_in_the_blue_kept_for_fills_and_rings(
    sheet: str,
) -> None:
    # On glass the fills' blue is under 4.5:1 over a white page; words and ticks take --accent-text.
    for where, selectors, decls in rules(sheet):
        assert decls.get("color") != "var(--accent)", (sheet, where, selectors)


@pytest.mark.parametrize(
    "sheet",
    [KEEP, "_watch_browse.css", "_watch_grid.css", "_watch_detail.css"],
)
def test_no_word_or_tick_inside_the_keep_menu_is_in_the_blue_kept_for_fills_and_rings(
    sheet: str,
) -> None:
    # Every menu built on the keep menu (picks, all titles, a download's) is its glass.
    inside = [
        (where, sels, decls)
        for where, sels, decls in rules(sheet)
        if any("watch-keep-menu" in sel for sel in sels)
    ]
    assert inside
    for where, selectors, decls in inside:
        assert decls.get("color") != "var(--accent)", (sheet, where, selectors)


def test_every_backdrop_filter_has_an_equal_webkit_one_in_the_same_rule() -> None:
    # Safari reads only the prefixed one: one half alone is no glass there, or no glass elsewhere.
    seen = 0
    for sheet in sorted(path.name for path in CSS_DIR.glob("*.css")):
        for where, selectors, decls in rules(sheet):
            if "backdrop-filter" in decls or "-webkit-backdrop-filter" in decls:
                seen += 1
                assert decls.get("backdrop-filter") == decls.get("-webkit-backdrop-filter"), (
                    sheet,
                    where,
                    selectors,
                )
    assert seen > 20


def test_the_pane_s_glass_paints_over_its_veil_and_under_what_it_holds() -> None:
    # The pane is a layer of its own, so its glass, a layer below what it holds, stays above the
    # veil, which comes before it: without, the veil would darken the glass.
    assert style(".you__panel", YOU)["z-index"] == "0"
    assert style(".you__panel::before", YOU)["z-index"] == "-1"


def test_what_the_pane_holds_fades_with_its_glass_and_never_before_it() -> None:
    for state, shown in ((".you__panel", "0"), (".you.is-open .you__panel", "1")):
        glass = style(state + "::before", YOU)
        held = style(state + " > *", YOU)
        assert glass["opacity"] == held["opacity"] == shown, state
        assert glass["transition"] == held["transition"], state


def test_the_pane_s_views_are_clipped_to_it_so_a_step_never_draws_outside_its_glass() -> None:
    assert style(".you__views", YOU)["overflow"] in ("hidden", "clip")


def test_on_a_phone_what_is_below_the_sheet_is_drawn_as_the_sheet_is() -> None:
    below = style(".you__panel::after", YOU, PHONE)
    sheet = style(".you__panel::before", YOU, PHONE)
    assert below["background"] == sheet["background"]
    assert "backdrop-filter" not in below


def test_on_a_phone_a_sheet_over_the_page_is_solid_so_nothing_reads_through_it() -> None:
    drawn = style(".you__panel::before", YOU, PHONE)
    assert drawn["background"] == "var(--g-opaque)"
    assert drawn["backdrop-filter"] == drawn["-webkit-backdrop-filter"] == "none"


@pytest.mark.parametrize(
    ("badge", "sheet"),
    [("#you .setg-pg .pf-head .yo-pic__badge", PROFILE), ("#you .ac-mark", ACTIVITY)],
)
def test_a_badge_on_a_picture_is_solid_and_lifted_by_the_cards_shadow(
    badge: str, sheet: str
) -> None:
    drawn = style(badge, sheet)
    assert _colour(drawn["background"], {})[3] == 1
    assert drawn["box-shadow"] == "var(--shadow-card)"


@pytest.mark.parametrize("sheet", [YOU, SETTINGS, PANELS, METER, KEEP, *PANEL_SHEETS])
def test_the_glass_s_tint_is_never_drawn_whole_as_a_ring(sheet: str) -> None:
    # Alone it is far darker than the glass it tints: a black ring there.
    for where, selectors, decls in rules(sheet):
        for prop in ("border", "border-color", "outline", "outline-color", "box-shadow"):
            assert "rgb(var(--g-tint))" not in decls.get(prop, ""), (where, selectors, prop)


def test_the_way_back_s_blue_word_keeps_4_5_to_1_at_rest_under_the_pointer_and_pressed() -> None:
    glass = _side_glass()
    for state, media in (
        (".you__back", None),
        (".you__back:hover", "(hover: hover)"),
        (".you__back:active", None),
    ):
        fill = style(state, YOU, media).get("background")
        under = _on(_fill(fill), glass) if fill else glass
        assert contrast(_on(token("--g-accent-text"), under), under) >= 4.5, state


BUTTON = "#you .setg-pg :is(.btn, .btn-test, .yo-mini, .yo-wide-btn)"


@pytest.mark.parametrize(("state", "media"), [("", None), (":hover", "(hover: hover)")])
def test_a_button_on_a_card_keeps_its_words_over_a_white_page_under_the_pointer(
    state: str, media: str | None
) -> None:
    fill = re.fullmatch(r"var\((--[\w-]+)\)", style(BUTTON + state, PARTS, media)["background"])
    lit = _over(_colour(_of_panel(fill[1]), {}), _card())
    assert contrast(_on(token("--t1"), lit), lit) >= 4.5


@pytest.mark.parametrize("lit", [False, True])
def test_a_found_word_keeps_4_5_to_1_on_its_mark_over_a_white_page(lit: bool) -> None:
    under = _card()
    if lit:
        row = "#you .setg-pg :is(.yo-row, .gl-row):is(a, button)::before"
        under = _over(_colour(style(row, PARTS)["background"], {}), under)
    marked = _over(_colour(style("#you .ac-e mark", ACTIVITY)["background"], {}), under)
    assert contrast(_on(token("--t1"), marked), marked) >= 4.5


def test_a_pressed_keep_menu_item_keeps_its_red_word_over_a_white_page() -> None:
    glass = _glass_over(WHITE, float(token("--g-a")), filtered=True)
    pressed = _on(_fill(style(".watch-keep-menu__item:active", KEEP)["background"]), glass)
    assert contrast(_on(token("--g-danger-text"), pressed), pressed) >= 4.5


@pytest.mark.parametrize(
    ("scope", "sheet"),
    [
        (".you__panel :focus-visible", YOU),
        (".profile-panel :focus-visible", NAV),
        (".nav-end :focus-visible", NAV),
        (".nav-glass .brand:focus-visible", NAV),
        (".ui-toast :focus-visible", TOASTS),
        (".login-card :focus-visible", LOGIN),
    ],
)
def test_the_keyboard_s_ring_on_a_glass_surface_takes_the_glass_s_ring_colour(
    scope: str, sheet: str
) -> None:
    assert style(scope, sheet)["outline-color"] == "var(--g-focus)"


def test_the_glass_s_ring_colour_stands_3_to_1_off_glass_over_a_white_and_a_black_page() -> None:
    ring = _colour("var(--g-focus)", {})
    assert ring[3] == 1
    alpha = float(token("--g-a"))
    for page in (WHITE, BLACK):
        for glass in (
            _glass_over(page, alpha, filtered=True),
            _glass_over(_on(token("--g-veil"), page), alpha, filtered=True),
        ):
            assert contrast(ring[:3], glass) >= 3, page


@pytest.mark.parametrize("sheet", [YOU, SETTINGS, PANELS, METER, *PANEL_SHEETS])
def test_every_ring_the_side_panels_draw_stands_3_to_1_off_their_glass_over_a_white_page(
    sheet: str,
) -> None:
    glass = _side_glass()
    for where, selectors, decls in rules(sheet):
        if any("forced-colors" in w for w in where) or not any(":focus" in s for s in selectors):
            continue
        for prop in ("outline", "outline-color"):
            colour = re.search(r"var\(--[\w-]+\)", decls.get(prop, ""))
            if colour:
                ring = _colour(colour[0], style("html.has-you", PARTS))
                assert contrast(_over(ring, glass), glass) >= 3, (where, selectors, prop)


def _oklch(value: str) -> tuple[float, float, float]:
    """The sRGB channels of an oklch(L C H) colour."""
    light, chroma, hue = (float(n) for n in re.fullmatch(r"oklch\((.+)\)", value)[1].split())
    a, b = chroma * math.cos(math.radians(hue)), chroma * math.sin(math.radians(hue))
    lc = (light + 0.3963377774 * a + 0.2158037573 * b) ** 3
    mc = (light - 0.1055613458 * a - 0.0638541728 * b) ** 3
    sc = (light - 0.0894841775 * a - 1.2914855480 * b) ** 3
    linear = (
        4.0767416621 * lc - 3.3077115913 * mc + 0.2309699292 * sc,
        -1.2684380046 * lc + 2.6097574011 * mc - 0.3413193965 * sc,
        -0.0041960863 * lc - 0.7034186147 * mc + 1.7076147010 * sc,
    )
    return tuple(
        255 * (12.92 * c if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055)
        for c in (min(1.0, max(0.0, c)) for c in linear)
    )


@pytest.mark.parametrize("sheet", [TILES, DISK])
@pytest.mark.parametrize("kind", ["movies", "tv", "anime", "other"])
def test_each_kind_s_mark_in_the_space_key_stands_3_to_1_off_the_panel_s_glass(
    kind: str, sheet: str
) -> None:
    scope = "#you .bd" if sheet == TILES else "#you"
    given = style(f"{scope} .space-c--{kind}", sheet)["--c"]
    colour = _of_panel(re.fullmatch(r"var\((--[\w-]+)\)", given)[1])
    assert contrast(_oklch(colour), _card()) >= 3


@pytest.mark.parametrize(
    ("free", "sheet"),
    [("#you .bd .space-seg--free", TILES), ("#you .dk-page .space-seg--free", DISK)],
)
def test_the_bar_s_free_part_keeps_a_width_that_reads_as_a_part_not_a_letter(
    free: str, sheet: str
) -> None:
    assert px(style(free, sheet)["min-width"]) >= 44


def test_the_bar_island_s_controls_draw_their_ring_on_its_glass_in_the_glass_s_ring_colour() -> (
    None
):
    meter = style(".space-meter:focus-visible", METER)
    width, _, colour = meter["outline"].split()
    assert colour == "var(--g-focus)"
    # The island ends at the controls' edges: a ring outside them would lie on the page.
    for offset in (
        meter["outline-offset"],
        style(".profile-btn:focus-visible", NAV)["outline-offset"],
    ):
        assert px(offset) + px(width) <= 0, offset


def test_below_900px_the_profile_button_s_ring_stays_inside_its_edge() -> None:
    narrow = "(max-width: 899.98px)"
    # Below 900px the button is a disc round the picture, its ring inside its edge.
    edge = px(style(".profile-btn", NAV)["min-width"]) / 2
    width = px(style(".space-meter:focus-visible", METER)["outline"].split()[0])
    ring_in = edge + px(style(".profile-btn:focus-visible", NAV)["outline-offset"])
    assert ring_in + width <= edge
    assert style(".profile-btn:focus-visible .profile-ava", NAV, narrow)["transform"] == "none"


def _matches(condition: str, w: int, h: int) -> bool:
    """Whether a screen of *w* by *h* meets an @media condition of widths and heights alone."""
    limits = {
        "min-width": lambda v: w >= v,
        "max-width": lambda v: w <= v,
        "max-height": lambda v: h <= v,
    }
    for alternative in _top_level(condition, ","):
        parts = re.findall(r"\(([\w-]+):\s*([\d.]+)px\)", alternative)
        if (
            parts
            and len(parts) == alternative.count("(")
            and all(limits[f](float(v)) for f, v in parts)
        ):
            return True
    return False


def _at(selector: str, sheet: str, w: int, h: int) -> dict[str, str]:
    """What the rules headed by *selector* declare on a screen of *w* by *h*, later winning."""
    merged: dict[str, str] = {}
    for where, selectors, decls in rules(sheet):
        if selector in selectors and all(
            not c.startswith("@") and _matches(c, w, h) for c in where
        ):
            merged.update(decls)
    return merged


def _length(value: str, w: int, scope: dict[str, str]) -> float:
    """A length in px on a screen *w* wide with no safe areas, *scope* giving the custom properties."""
    for _ in range(4):
        value = re.sub(r"env\([^()]*\)", "0px", value)
        value = re.sub(
            r"var\((--[\w-]+)(?:,\s*([^()]*(?:\([^()]*\))?[^()]*))?\)",
            lambda m: scope.get(m[1], m[2] or ""),
            value,
        )
    value = at_default(value)
    value = value.replace("100vw", f"{w}px").replace("100%", f"{w}px").replace("calc", "")
    value = value.replace("px", "")
    # Numbers, signs, brackets and min/max alone are left by now: anything else is not a length.
    assert re.fullmatch(r"(?:[\d.\s+\-*/(),]|min|max)+", value), value
    return float(eval(value, {"__builtins__": {}, "min": min, "max": max}))


# Phones upright and on their side, a small window, a desktop, and the edges of their rules.
SCREENS = [(402, 874), (440, 956), (667, 375), (700, 420), (874, 402), (1024, 560), (1440, 900)]


@pytest.mark.parametrize(("w", "h"), SCREENS)
def test_a_message_stands_at_the_pane_s_foot_clear_of_the_last_row(w: int, h: int) -> None:
    toast = _at("html.has-you:not(.has-player) #ui-toast-host", PARTS, w, h)
    scope = {"--pad": f"{min(40, max(20, w * 0.04))}px", "--foot": "0px", "--side": "16px"}
    bottom = _length(toast["bottom"], w, scope)
    pane = {**style(".you", YOU), **_at(".you__panel", YOU, w, h), **scope}
    under = 0.0
    if w >= 700:
        # Centred on the panel at its side, and no wider than it.
        under = _length(pane["bottom"], w, pane)
        width = _length(pane["width"], w, pane)
        centre = _length(pane["right"], w, pane) + width / 2
        assert toast["transform"] == "translateX(50%)"
        assert _length(toast["right"], w, scope) == pytest.approx(centre, abs=1)
        assert _length(toast["max-width"], w, scope) <= width
    else:
        assert _length(toast["left"], w, scope) == _length(toast["right"], w, scope) == 16
    # The panel's foot, above its own edge.
    assert bottom > under
    # A message of one line is 48 high: the end of the page scrolls above it.
    page = _at("#you .stx__body:not(.bd)", PARTS, w, h)["padding"]
    end = _top_level(page.replace(" !important", ""), " ")[2]
    assert _length(end, w, scope) >= bottom - under + 48


def test_the_pane_s_glass_reaches_to_its_edge_so_what_it_holds_sits_inside_it_evenly() -> None:
    glass = style(".you__panel::before", YOU)
    assert style(".you__panel", YOU)["padding"] == re.match(r"(\S+) solid", glass["border"])[1]
    phone = style(".you__panel::before", YOU, PHONE)["border-width"]
    assert style(".you__panel", YOU, PHONE)["padding"] == phone


def test_a_button_on_a_card_lights_under_the_pointer() -> None:
    rest, lit = (
        _colour(_of_panel(re.fullmatch(r"var\((--[\w-]+)\)", drawn["background"])[1]), {})
        for drawn in (style(BUTTON, PARTS), style(BUTTON + ":hover", PARTS, "(hover: hover)"))
    )
    assert lit[3] > rest[3]


def test_a_filter_menu_option_under_the_pointer_keeps_its_quiet_count_over_a_white_page() -> None:
    menu = "html.has-you :is(.gl-menu, .watch-keep-menu, .usr-menu, .hx-menu, .gl-sheet, .reauth-sheet, .ui-confirm-card, .ui-toast)"
    glass = _over(
        _colour(style(menu, PARTS)["background"].removesuffix(" !important"), {}), _pane()
    )
    option = style("#you .hx-opt:hover", ACTIVITY, "(hover: hover)")["background"]
    lit = _over(_colour(option, {}), glass)
    count = style("#you .hx-opt small", ACTIVITY)["color"]
    assert count == "var(--soft)"
    assert contrast(_over(_colour(_of_panel("--soft"), {}), lit), lit) >= 4.5


def test_no_view_s_fade_is_forced_over_the_step_s_own() -> None:
    for where, selectors, decls in rules(YOU):
        if any(".you-view" in s for s in selectors):
            assert "!important" not in decls.get("opacity", ""), (where, selectors)


def _on_tint_over_white_glass(tint: str) -> tuple[float, ...]:
    *channels, alpha = _colour(tint, {})
    under = _glass_over(WHITE, float(token("--g-a")), filtered=True)
    return tuple(alpha * c + (1 - alpha) * u for c, u in zip(channels, under, strict=True))


@pytest.mark.parametrize(
    ("message", "need"), [(".login-msg", 4.5), (".login-msg.is-wait", 4.7), (".fpc-eyebrow", 4.7)]
)
def test_the_sign_in_card_s_red_and_amber_words_hold_on_their_tints_over_a_white_page(
    message: str, need: float
) -> None:
    # Amber small words get a margin over 4.5: the browser's blur lands a little under the model.
    drawn = style(message, LOGIN)
    word = re.fullmatch(r"var\((--[\w-]+)\)", drawn["color"])[1]
    lifted = _resolve(style(".login-card", LOGIN)[word])
    under = _on_tint_over_white_glass(drawn["background"])
    assert contrast(_on(lifted, under), under) >= need, (message, lifted)


@pytest.mark.parametrize(
    "surface",
    [
        (".login-card", LOGIN),
        (".watch-all__head", GRID),
    ],
)
def test_rings_on_glass_take_the_lifted_blue_and_keep_3_to_1_over_a_white_page(
    surface: tuple[str, str],
) -> None:
    assert style(*surface)["--accent"] == "var(--g-accent)"
    # --g-accent is worked out where the tokens declare it, from the page's own blue.
    blue = _colour(token("--g-accent"), {"--accent": token("--accent")})
    glass = _glass_over(WHITE, float(token("--g-a")), filtered=True)
    assert contrast(_over(blue, glass), glass) >= 3


def test_every_ring_the_error_card_draws_is_the_glass_s_ring_colour() -> None:
    for where, selectors, decls in rules("_error.css"):
        if any("forced-colors" in w for w in where) or not any(":focus" in s for s in selectors):
            continue
        for prop in ("outline", "outline-color"):
            colour = re.search(r"var\(--[\w-]+\)", decls.get(prop, ""))
            if colour:
                assert colour[0] == "var(--g-focus)", (selectors, prop)


def test_the_sign_in_field_s_drawn_ring_is_the_glass_s_ring_colour() -> None:
    # The field's ring is drawn by its box, over an outline made transparent.
    ring = style(".login-box::after", LOGIN)["box-shadow"]
    assert ring.startswith("inset 0 0 0 2px var(--g-focus),"), ring


def test_a_new_password_s_field_on_the_card_takes_the_glass_s_ring_and_a_wrong_one_its_red() -> (
    None
):
    # The password form's own sheet rings its field in the page's blue, stronger than the card's
    # every-ring rule.
    field = '.login-card .pwd .inp:not([aria-invalid="true"]):focus-visible'
    assert style(field, LOGIN)["outline-color"] == "var(--g-focus)"


@pytest.mark.parametrize(("state", "veil"), [("", "--g-s2"), (":focus", "--g-s3")])
def test_a_field_the_browser_fills_in_on_the_card_is_masked_opaque_as_the_card_draws_it(
    state: str, veil: str
) -> None:
    mask = style(
        f".login-card :is(.pwd-box > .inp, .login-field input, .login-field textarea):autofill{state}",
        LOGIN,
    )
    colour = mask["box-shadow"].split("99px ", 1)[1]
    colour = colour.replace("calc(var(--g-a) * 100%)", f"{float(token('--g-a')) * 100}%")
    drawn = _colour(colour, {})
    assert drawn[3] == 1, "the browser's own fill shows through"
    # The field, empty or focused: its veil over the card over a dark page.
    field = _on(token(veil), _glass_over((0.0, 0.0, 0.0), float(token("--g-a")), True))
    assert all(abs(a - b) < 1 for a, b in zip(drawn[:3], field, strict=True)), (drawn, field)


def test_the_sign_in_card_s_link_is_a_word_lifted_for_glass() -> None:
    assert style(".security-note a", LOGIN)["color"] == "var(--accent-text)"


def test_a_pointer_over_the_download_page_s_button_eases_light_over_the_tint() -> None:
    # Only for a pointer that hovers: on touch, a tap would leave it lit.
    assert ":hover" not in "".join(s for w, sels, _ in rules(SHARE) if not w for s in sels)
    lit = style(".share-bar .btn:hover", SHARE, "(hover: hover)")
    assert lit["background-color"].startswith("color-mix(in srgb, var(--g-thin),"), lit


def test_the_trailer_fades_the_bar_s_parts_and_not_the_bar_that_holds_their_glass() -> None:
    # All of the bar is drawn in one sheet, so no later rule of another can undo the fade.
    assert not any(".share-bar" in s for _, sels, _ in rules(DL_PAGE) for s in sels)
    playing = ".share-bar:has(~ main .is-trailer)"
    assert "opacity" not in style(playing, SHARE)
    assert style(f"{playing} > *", SHARE)["opacity"] == "0"
    moves = style(".share-bar .btn", SHARE)["transition"]
    # The button's own moves, and the fade.
    assert moves.startswith("var(--btn-moves),") and "opacity" in moves, moves
    assert style(".btn", "_buttons.css")["transition"] == "var(--btn-moves)"


@pytest.mark.parametrize(
    ("head", "sheet"),
    [(".watch-all__head", GRID)],
)
def test_a_grid_s_sticky_head_is_glass_with_its_words_lifted_for_it(head: str, sheet: str) -> None:
    glass = style(head.replace("__head", "__glass"), sheet)
    assert glass["background"] == "var(--g-thin)"
    assert glass["backdrop-filter"] == glass["-webkit-backdrop-filter"] == "var(--g-filter)"
    words = style(head, sheet)
    under = _glass_over(WHITE, float(token("--g-a")), filtered=True)
    for name in ("--t2", "--t3", "--t4"):
        assert contrast(_on(_resolve(words[name]), under), under) >= 4.5, (head, name)


# Each control on a grid's head: the sheet that draws it, at rest and then in each lit state.
HEAD_CONTROLS = [
    (
        ".watch-all__head",
        GRID,
        "_watch_browse.css",
        ".row-tool",
        (":hover", '[aria-expanded="true"]', ':not([aria-disabled="true"]):active'),
    ),
    (".watch-all__head", GRID, GRID, ".watch-all__back", (":hover", ":active")),
]


@pytest.mark.parametrize(("head", "head_sheet", "sheet", "control", "lit"), HEAD_CONTROLS)
@pytest.mark.parametrize("page", [WHITE, (0.0, 0.0, 0.0)], ids=["white", "black"])
def test_a_lit_control_on_a_grid_s_head_shows_lighter_than_at_rest_with_words_that_hold(
    head: str,
    head_sheet: str,
    sheet: str,
    control: str,
    lit: tuple[str, ...],
    page: tuple[float, ...],
) -> None:
    scope = style(head, head_sheet)
    glass = _glass_over(page, float(token("--g-a")), filtered=True)
    rest = style(control, sheet)
    at_rest = _over(_colour(rest.get("background", "transparent"), scope), glass)
    for state in lit:
        media = "(hover: hover)" if state == ":hover" else None
        drawn = {**rest, **style(control + state, sheet, media)}
        under = _over(_colour(drawn["background"], scope), glass)
        # A solid grey over glass on a bright page shows darker than the glass, not lighter.
        assert sum(under) > sum(at_rest) and contrast(under, at_rest) >= 1.1, control + state
        words = _over(_colour(drawn.get("color", "var(--t1)"), scope), under)
        assert contrast(words, under) >= 4.5, (control + state, round(contrast(words, under), 2))


@pytest.mark.parametrize(("glass", "sheet"), [(".watch-all__glass", GRID)])
def test_in_forced_colours_a_grid_s_head_is_always_a_boxed_surface(glass: str, sheet: str) -> None:
    forced = style(glass, sheet, "(forced-colors: active)")
    assert forced["opacity"] == "1" and forced["border-bottom-color"] == "CanvasText", forced


def test_the_share_note_s_words_hold_on_its_card_over_a_white_page() -> None:
    word = style(".share-note p", SHARE)["color"]
    lifted = _colour(word, style(".login-card", LOGIN))
    glass = _glass_over(WHITE, float(token("--g-a")), filtered=True)
    assert contrast(_over(lifted, glass), glass) >= 4.5
