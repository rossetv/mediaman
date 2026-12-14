"""The top bar: islands of glass over the top of the page, with no row or strip of its own until a
phone's page scrolls under it."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.templating import Jinja2Templates
from starlette.requests import Request

from tests.unit.web._css import style

_WEB = Path(__file__).resolve().parents[3] / "src" / "mediaman" / "web"
_TEMPLATES = Jinja2Templates(directory=str(_WEB / "templates"))
NAV = _WEB / "static/css/_nav.css"
TOKENS = _WEB / "static/css/_tokens.css"
SEARCH = _WEB / "static/css/_watch_search.css"
PHONE = "(max-width: 699.98px)"


def _request(path: str, role: str = "admin") -> Request:
    state = {"user_role": role, "username": "robin"}
    return Request(
        {"type": "http", "path": path, "query_string": b"", "headers": [], "state": state}
    )


def _bar(template: str, path: str = "/", role: str = "admin", **ctx: object) -> str:
    html = _TEMPLATES.env.get_template(template).render(request=_request(path, role), **ctx)
    return html.split('<header class="nav-glass')[1].split("</header>")[0]


def _css(path: Path) -> str:
    return re.sub(r"/\*.*?\*/", "", path.read_text(encoding="utf-8"), flags=re.S)


def _blocks(css: str) -> list[tuple[str, int, int]]:
    """Each top-level at-rule (`@media ...`, `@supports ...`): its prelude, start and end."""
    out = []
    for m in re.finditer(r"@(?:media|supports|keyframes)([^{]*)\{", css):
        if out and m.start() < out[-1][2]:
            continue
        depth, i = 1, m.end()
        while depth:
            depth += {"{": 1, "}": -1}.get(css[i], 0)
            i += 1
        out.append((m.group(1), m.start(), i))
    return out


def _inside(css: str, at: str) -> str:
    """The bodies of every at-rule whose prelude holds *at*."""
    return "".join(css[css.index("{", s) + 1 : e - 1] for pre, s, e in _blocks(css) if at in pre)


def _outside(css: str) -> str:
    """What stands outside every at-rule."""
    for _, s, e in reversed(_blocks(css)):
        css = css[:s] + css[e:]
    return css


def _of(selector: str, css: str) -> str:
    return "".join(
        body
        for head, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css)
        if selector in [s.strip() for s in re.split(r",(?![^()]*\))", head)]
    )


def test_the_storage_and_the_profile_button_share_one_island_after_the_search() -> None:
    bar = _bar("_watch_bar.html", is_admin=True, view="rows", q="")

    end = bar.split('<div class="nav-end">')[1]
    assert "space-meter" in end and "profile-btn" in end
    assert bar.index('id="watch-search"') < bar.index('<div class="nav-end">')


def test_a_viewer_s_island_at_the_end_holds_the_profile_button_alone() -> None:
    end = _bar("_watch_bar.html", role="viewer", is_admin=False, view="rows", q="").split(
        '<div class="nav-end">'
    )[1]

    assert "profile-btn" in end and "space-meter" not in end


@pytest.mark.parametrize("path", ["/", "/watch/movie/1"])
def test_watch_is_the_current_page_at_its_root_address_and_under_it(path) -> None:
    brand = re.search(r'<a class="brand"[^>]*>', _bar("_nav.html", path)).group(0)  # type: ignore[union-attr]

    assert 'aria-current="page"' in brand


def test_another_page_does_not_mark_watch_as_current() -> None:
    assert 'aria-current="page"' not in _bar("_nav.html", "/downloads")


def test_the_bar_draws_no_row_of_its_own_and_lets_a_press_between_its_islands_through() -> None:
    css = _css(NAV)

    # Its one layer (the fade under what has scrolled) is clear at rest, takes no press and blurs nothing.
    layer = _of(".nav-glass::before", _outside(css))
    assert "opacity: 0" in layer and "pointer-events: none" in layer
    assert "backdrop-filter" not in layer
    assert "opacity: 1" in _of(".nav-glass.is-scrolled::before", _outside(css))
    own = _of(".nav-glass", _outside(css))
    assert "background" not in own
    assert "pointer-events: none" in own
    assert "pointer-events: auto" in _of(".nav-glass > *", _outside(css))


def test_on_a_phone_the_whole_bar_turns_solid_once_scrolled_and_is_clear_at_the_top() -> None:
    css = _css(NAV)
    phone = _inside(css, PHONE)
    layer = _of(".nav-glass::before", phone)
    # The islands' blur, so it is calmed with theirs under a sheet over the whole screen.
    assert "backdrop-filter: var(--isle-blur)" in layer
    # Clear at the top, never in the way of a press, and fading in rather than snapping.
    base = _of(".nav-glass::before", _outside(css))
    assert "opacity: 0" in base and "pointer-events: none" in base
    assert "transition: opacity var(--dur) var(--ease-out)" in base
    assert "opacity: 1" in _of(".nav-glass.is-scrolled::before", _outside(css))
    assert "-webkit-backdrop-filter: var(--isle-blur)" in layer
    # Wholly opaque, so no heading passing under it reads through at all.
    assert "background: var(--g-opaque)" in layer
    # Drawn by a layer of its own: on the bar, a blur would hold what is fixed in it.
    assert "backdrop-filter" not in _of(".nav-glass", phone)


def test_the_islands_turn_solid_where_glass_cannot_be_drawn_or_is_not_wanted() -> None:
    # The islands draw the glass tokens, so the tokens' own fallbacks reach them.
    own = _of(".nav-glass", _outside(_css(NAV)))
    assert "--isle: var(--g-thin)" in own and "--isle-blur: var(--g-filter)" in own
    tokens = _css(TOKENS)
    for at in ("(prefers-reduced-transparency: reduce)", "not ((backdrop-filter"):
        solid = _of(":root", _inside(tokens, at))
        assert "--g-filter: none" in solid, at
        assert float(re.search(r"--g-a: ([\d.]+)", solid)[1]) >= 0.94, at


def test_in_forced_colours_every_island_is_a_system_coloured_box() -> None:
    css = _css(NAV)
    for island in (".nav-end", ".nav-back"):
        assert "border: 1px solid var(--isle-edge)" in _of(island, _outside(css)), island
    own = _of(".nav-glass", _outside(css))
    assert "--isle: var(--g-thin)" in own and "--isle-edge: var(--g-edge)" in own
    forced = _of(":root", _inside(_css(TOKENS), "(forced-colors: active)"))
    assert "--g-thin: Canvas" in forced and "--g-edge: CanvasText" in forced


def test_on_a_phone_the_search_is_a_44px_round_button_at_the_top() -> None:
    phone = _of(".wbar .watch-search", _inside(_css(SEARCH), PHONE))

    assert "width: 44px" in phone and "height: 44px" in phone
    assert "bottom" not in phone and "position: fixed" not in phone


CSS = _WEB / "static/css"
WATCH = CSS / "_watch.css"
NARROW = "(max-width: 319.98px)"


def _contexts(css: str) -> list[tuple[str, str]]:
    """Every rule set's at-rule prelude ('' outside any) and its body."""
    return [("", _outside(css))] + [
        (pre, css[css.index("{", s) + 1 : e - 1]) for pre, s, e in _blocks(css)
    ]


def _px(value: str, nav: int, lift: str) -> float:
    value = re.sub(r"var\(--banner-lift(?:, [^()]+)?\)", lift, value)
    value = re.sub(r"var\(--banner-head, ([^()]+)\)", r"\1", value)
    value = value.replace("var(--nav-h)", f"{nav}px").replace("calc", "").replace("px", "")
    return float(eval(value, {"__builtins__": {}}))


def test_watch_s_hero_keeps_its_words_clear_of_the_bar_whatever_its_padding() -> None:
    lifted = _of("#watch-browse > .watch-banner:first-child", _outside(_css(SEARCH)))
    lift = re.search(r"--banner-lift: ([^;]+);", lifted)
    lift_px = lift.group(1).strip() if lift else "0px"
    seen = 0
    for pre, body in _contexts(_css(WATCH)):
        navs = [64] if "max-width: 5" in pre or "max-width: 699" in pre else [64, 72]
        for head, decls in re.findall(r"([^{}]+)\{([^{}]*)\}", body):
            if not any(
                s.strip().startswith(".watch-banner") and " " not in s.strip()
                for s in head.split(",")
            ):
                continue
            pads = re.findall(r"(?<![\w-])padding(-block|-top)?:\s*([^;]+);", decls)
            if not pads:
                continue
            top = re.split(r"\s+(?![^()]*\))", pads[-1][1].strip())[0]
            # --banner-head stands for its fallback, or for any value a rule gives it.
            tops = [top]
            if "var(--banner-head" in top:
                tops += [d.strip() for d in re.findall(r"--banner-head: ([^;]+);", _css(WATCH))]
            for nav in navs:
                for each in tops:
                    seen += 1
                    # The hero is drawn from the top of the window, under the bar.
                    assert _px(each, nav, lift_px) - nav >= 8, (pre, head.strip(), each, nav)
    assert seen >= 5


def test_history_panes_tools_blur_the_list_under_them_and_draw_no_glass_up_behind_the_bar() -> None:
    css = _outside(_css(CSS / "_history.css"))

    # Once the list passes under them, the tools blur it, so its words never show through theirs.
    assert "backdrop-filter: blur(" in _of(".hx-tools.is-stuck", css)
    assert not _of(".hx-tools::after", css)


def test_all_titles_head_comes_to_rest_under_the_bar_at_every_width() -> None:
    grid = _css(CSS / "_watch_grid.css")
    for pre, body in _contexts(grid):
        for top in re.findall(r"(?<![\w-])top: ([^;]+);", _of(".watch-all__head", body)):
            assert top in ("var(--nav-h)", "0") or "max-height: 500px" in pre, (pre, top)
        for low in re.findall(r"min-height: ([^;]+);", _of(".watch-all", body)):
            assert "var(--nav-h)" in low, (pre, low)


def test_the_logo_stands_on_the_page_s_edge_and_never_moves_as_its_island_fades_in() -> None:
    css = _css(NAV)
    brand = _of(".nav-glass .brand", _outside(css))
    room = re.search(r"padding: 0 (\d+)px", brand).group(1)  # type: ignore[union-attr]

    # Its own padding is pulled out past the edge, so the logo starts where the headings do.
    assert re.search(rf"margin: 0 \d+px 0 -{room}px", brand)
    assert "transform" not in brand
    assert "transform" not in _of(".nav-glass.is-scrolled .brand", _outside(css))
    assert "transform" not in _of(".wbar .brand > *", _css(CSS / "_watch_search.css"))


def test_on_a_phone_the_end_island_is_never_narrower_than_what_it_holds() -> None:
    phone = _inside(_css(NAV), PHONE)
    alone = re.findall(r"min-width: (\d+)px", _of(".nav-end", phone))
    with_meter = re.findall(r"min-width: (\d+)px", _of(".nav-end:has(> .space-meter)", phone))

    # A 44px profile button, and a 44px meter with a 4px gap; a 1px edge each side.
    assert alone and int(alone[-1]) >= 44 + 2
    assert with_meter and int(with_meter[-1]) >= 44 + 4 + 44 + 2


def test_on_a_zoomed_phone_the_start_of_the_bar_gives_way_to_the_profile_button() -> None:
    narrow = _inside(_css(NAV), NARROW)
    assert "display: none" in _of(".nav-glass .brand", narrow)
    back = _of(".nav-back", narrow)
    assert "font-size: 0" in back and "width: 44px" in back
    assert "display: none" in _of(
        ".nav-end .space-meter", _inside(_css(NAV), "(max-width: 189.98px)")
    )


def test_the_storage_meter_is_a_finger_wide_however_little_room_it_has() -> None:
    for pre, body in _contexts(_css(CSS / "_watch_space.css")):
        for head, decls in re.findall(r"([^{}]+)\{([^{}]*)\}", body):
            if not any(s.strip().endswith(".space-meter") for s in head.split(",")):
                continue
            for low in re.findall(r"min-width: (\d+)px", decls):
                assert int(low) >= 44, (pre, head.strip())
            assert "min-width: 0" not in decls, (pre, head.strip())


def test_a_tap_on_the_phone_search_s_backdrop_does_not_reach_the_page() -> None:
    backdrop = _of(".wbar::after", _inside(_css(SEARCH), PHONE))

    assert "pointer-events: auto" in backdrop


def test_the_downloads_panel_is_solid_and_on_a_phone_a_sheet_that_slides_from_the_foot() -> None:
    # A see-through tint whose blur is not drawn lets the page's words read through the panel's.
    assert style(".dl-pop__panel", "_nav.css")["background"] == "var(--g-opaque)"
    sheet = style(".dl-pop__panel", "_nav.css", PHONE)
    assert "background" not in sheet
    # It slides, as the Profile and Storage sheets do: it does not fade.
    assert sheet["opacity"] == "1"
    assert sheet["transform"] == "translateY(100%)"
    assert style(".dl-pop[open] .dl-pop__panel", "_nav.css", PHONE)["transform"] == "none"
    assert style(".dl-pop[open]", "_nav.css", PHONE)["background-color"] == "var(--g-dim)"


def test_on_a_phone_the_bar_takes_no_blur_under_its_own_sheets_once_their_dim_is_in() -> None:
    # Downloads and the profile menu (nav.js marks the page while either is open on a phone): the
    # bar's layer and its islands drop their blur as the dim finishes fading in.
    phone = _inside(_css(NAV), PHONE)
    calm = _of("html.has-nav-sheet .nav-glass", phone)
    assert "animation: isle-calm var(--dur) step-end forwards" in calm
    # With no blur the page would read through the plain dim and the glass: the fill turns solid,
    # moving over the same time as the blur waits, so the blur goes only once nothing shows by it.
    assert "--isle: var(--g-solid)" in calm
    assert "transition: --isle var(--dur) var(--ease-out)" in _of(".nav-glass", phone)
    assert re.search(r'@property --isle \{ syntax: "<color>"; inherits: true;', _css(NAV))


def test_a_page_put_back_scrolled_takes_the_bar_s_glass_with_no_fade() -> None:
    css = _css(NAV)
    # Until the person moves the page (nav.js), neither the bar's glass nor the brand's shadow fades.
    assert "transition: none" in _of(".nav-glass.is-still::before", _outside(css))
    assert "transition: none" in _of(".nav-glass.is-still .brand::before", _outside(css))


def _calc(expr: str, vars_: dict[str, float]) -> float:
    """A CSS length made of var(), calc(), min(), max() and clamp(), worked out in px."""
    for _ in range(10):
        expr = re.sub(r"var\((--[\w-]+)\)", lambda m: f"({vars_[m.group(1)]})", expr)
    expr = re.sub(r"(\d)px", r"\1", expr).replace("calc(", "(")
    return float(
        eval(expr, {"min": min, "max": max, "clamp": lambda lo, v, hi: max(lo, min(v, hi))})
    )


@pytest.mark.parametrize("island", [500, 700, 900, 1100])
@pytest.mark.parametrize("width", [1100, 1280, 1440, 1920])
def test_the_open_search_field_stops_short_of_the_end_island_by_the_bars_gap(
    width: int, island: int
) -> None:
    desktop = "(min-width: 1100px)"
    bar = style(".nav-glass.wbar", "_nav.css", desktop)
    v: dict[str, float] = {"--l": 150.0, "--r": float(island), "--w": float(width)}
    v["--wshut"] = _calc(style(".wbar", "_watch_search.css")["--wshut"], v)
    v["--wmid"] = _calc(bar["--wmid"], v)
    opened = _calc(bar["--wopen"], v)
    right = v["--wmid"] + opened / 2
    # The island starts 2px past --r, and the bar's gap is 8px: the field is never nearer, and
    # sits exactly there where it is capped.
    assert right <= island + 2 - 8 + 1e-6
    if opened < 640 and opened > v["--wshut"]:
        assert right == pytest.approx(island + 2 - 8)
    assert opened >= v["--wshut"]
    assert style(".nav-glass.wbar .watch-search", "_nav.css", desktop)["left"] == "var(--wmid)"
