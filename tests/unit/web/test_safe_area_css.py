"""What is fixed at an edge of the window stays clear of a phone's notch, island and home
indicator: each length is worked out with the insets of an iPhone held upright or on its side."""

import re

import pytest

from tests.unit.web._css import at_default
from tests.unit.web.test_watch_css import SHEET, _of

CSS = SHEET.parent
PHONE = "(max-width: 699.98px)"
WIDE = "(min-width: 700px)"
UPRIGHT = {"top": 62, "right": 0, "bottom": 34, "left": 0}
SIDEWAYS = {"top": 0, "right": 62, "bottom": 21, "left": 62}
NO_INSETS = {"top": 0, "right": 0, "bottom": 0, "left": 0}


def _last(prop: str, decls: str) -> str:
    return re.findall(rf"(?<![\w-]){re.escape(prop)}:\s*([^;]+)", decls)[-1].strip()


def _px(value: str, insets: dict[str, int], **vars_: float) -> float:
    """What a length comes to in pixels with *insets*, the custom properties given as *vars_*;
    the page's side padding, --pad, at its narrowest unless given."""
    vars_.setdefault("pad", max(20, insets["left"], insets["right"]))
    value = re.sub(r"env\(safe-area-inset-(\w+)(?:,[^()]*)?\)", lambda m: str(insets[m[1]]), value)
    value = re.sub(
        r"var\(--([\w-]+)(?:,\s*([^()]*))?\)",
        lambda m: str(vars_.get(m[1].replace("-", "_"), m[2] or "")),
        value,
    )
    value = at_default(value).replace("calc", "").replace("px", "")
    return float(eval(value, {"__builtins__": {}}, {"max": max, "min": min}))


def _nav_h(insets: dict[str, int], phone: bool) -> float:
    rule = _of(":root", PHONE if phone else None, CSS / "_nav.css")
    return _px(_last("--nav-h", rule), insets)


@pytest.mark.parametrize("insets", [NO_INSETS, UPRIGHT])
def test_the_wide_search_pill_stands_in_the_middle_of_the_bar_below_the_notch(insets) -> None:
    # The islands are 44px high in the middle of the bar's own 72px, under the inset.
    top = _last("top", _of(".wbar .watch-search", sheet=CSS / "_watch_search.css"))
    assert _px(top, insets, nav_h=_nav_h(insets, False), ph=44) == insets["top"] + 14


def test_a_phone_s_focused_search_field_and_its_sheet_sit_below_the_island() -> None:
    sheet = CSS / "_watch_search.css"
    field = _px(
        _last("top", _of(".wbar .watch-search.is-focus", PHONE, sheet)), UPRIGHT, seen_top=0
    )
    # Where the bar's islands are on a phone: in the middle of its 64px, under the inset.
    assert field == UPRIGHT["top"] + 10
    below = _px(_last("top", _of(".watch-sheet", PHONE, sheet)), UPRIGHT, seen_top=0)
    assert below - field == 72 - 10


@pytest.mark.parametrize("insets", [SIDEWAYS, UPRIGHT])
def test_the_settings_save_bar_keeps_its_buttons_off_the_home_indicator(insets) -> None:
    # one rule at every width: the bar sits at the foot of the pane, held up or on its side
    sheet = CSS / "_settings_pg.css"
    assert re.findall(r"\.stx-save \{[^}]*padding", sheet.read_text()) and not any(
        "padding" in _of(".stx-save", media, sheet) for media in (PHONE, "(max-width: 380px)")
    )
    padding = _last("padding", _of(".stx-save", None, sheet))
    # Its lengths, a function counting as one: the third is the bottom, or with two, the first.
    lengths = re.findall(r"(?:[\w.-]+\((?:[^()]|\([^()]*\))*\)|\S)+", padding)
    bottom = lengths[2] if len(lengths) > 2 else lengths[0]
    assert _px(bottom, insets) >= insets["bottom"]


def test_toasts_at_the_foot_of_the_screen_stand_above_the_home_indicator() -> None:
    feedback = CSS / "_ui_feedback.css"
    wide = _px(_last("bottom", _of(".ui-toast-host", WIDE, feedback)), SIDEWAYS, toast_bottom=20)
    assert wide >= SIDEWAYS["bottom"]
    watch = _of("html.has-watch-search .ui-toast-host", PHONE, feedback)
    assert _px(_last("--toast-foot", watch), UPRIGHT) >= UPRIGHT["bottom"]


@pytest.mark.parametrize("insets", [NO_INSETS, UPRIGHT])
def test_a_phone_s_tv_bar_is_off_the_home_indicator_and_what_stands_over_it_rises_with_it(
    insets,
) -> None:
    remote = CSS / "_tv_remote.css"
    bar = _px(_last("bottom", _of(".tv-mini", PHONE, remote)), insets)
    assert bar >= max(8, insets["bottom"])
    toast = _of("html.has-tv-mini.has-watch-search .ui-toast-host", PHONE, remote)
    assert _px(_last("--toast-foot", toast), insets) - bar >= 68
    # The AI's answer stands in the page's flow, nothing of it fixed at the foot: the room the
    # page keeps under its last line lifts the answer's last row over the bar.
    ask = (CSS / "_watch_ask.css").read_text(encoding="utf-8")
    assert not re.search(r"\.ask[\w-]*[^{}]*\{[^}]*position:\s*fixed", ask)
    body = _of("html.has-tv-mini:not(.is-tv-mini-leaving) body", PHONE, remote)
    assert _px(_last("padding-bottom", body), insets) - bar >= 68


def _only(selector: str, media: str, sheet) -> str:
    """The declarations of *selector* inside the `@media` blocks asking for exactly *media*."""
    css = re.sub(r"/\*.*?\*/", "", sheet.read_text(encoding="utf-8"), flags=re.S)
    blocks = r"@media ([^{]+)\{((?:[^{}]*\{[^{}]*\})*)\s*\}"
    text = "".join(body for query, body in re.findall(blocks, css) if query.strip() == media)
    return "".join(
        body
        for head, body in re.findall(r"([^{}]+)\{([^{}]*)\}", text)
        if selector in [s.strip() for s in re.split(r",(?![^()]*\))", head)]
    )


def test_the_storage_panel_and_its_toasts_keep_clear_of_a_sideways_phone_s_notch() -> None:
    space = CSS / "_watch_space.css"
    panel = _of(".space__panel", sheet=space)
    nav_h = _nav_h(SIDEWAYS, False)
    for side in ("top", "right", "bottom"):
        assert _px(_last(side, panel), SIDEWAYS, nav_h=nav_h) >= max(12, SIDEWAYS[side])
    host = "html.has-space body .ui-toast-host"
    # Where the page beside the panel holds them, the toasts stand at its left, off the notch.
    beside = _only(host, "(min-width: 1100px)", space)
    assert _px(_last("left", beside), SIDEWAYS) >= SIDEWAYS["left"]
    # Narrower, they stand inside the panel from its right, above its foot. The panel itself
    # clears the left notch even at the narrowest width of that band.
    band = "(min-width: 700px) and (max-width: 1099.98px)"
    inside = _only(host, band, space)
    assert "left" not in re.findall(r"(?<![\w-])([\w-]+):", inside)
    right = _px(_last("right", panel), SIDEWAYS)
    assert _px(_last("right", inside), SIDEWAYS) >= right >= SIDEWAYS["right"]

    def panel_left(width: int) -> float:
        return width - right - _px(_last("width", panel).replace("100vw", f"{width}px"), SIDEWAYS)

    assert panel_left(700) >= SIDEWAYS["left"]
    widest_toast = _px(
        _last("max-width", _of(".ui-toast-host", sheet=CSS / "_ui_feedback.css")).replace(
            "100vw", "700px"
        ),
        SIDEWAYS,
    )
    assert 700 - _px(_last("right", inside), SIDEWAYS) - widest_toast >= panel_left(700)
    # Above the panel's foot, so above the home indicator too.
    panel_bottom = _px(_last("bottom", panel), SIDEWAYS)
    assert _px(_last("bottom", inside), SIDEWAYS) > panel_bottom >= SIDEWAYS["bottom"]
    # Too short for the list to give up room: the toast lies over the panel's foot, edge to
    # edge inside the panel, at every width of the band, off the notch and the home indicator.
    over = _only(host, band + " and (max-height: 500px)", space)
    toast_right = _px(_last("right", over), SIDEWAYS)
    assert toast_right >= right >= SIDEWAYS["right"]
    for width in (700, 844, 932, 1099):
        left = _px(_last("left", over).replace("100vw", f"{width}px"), SIDEWAYS)
        assert left >= panel_left(width) >= SIDEWAYS["left"]
        assert width - toast_right > left
    assert _px(_last("bottom", over), SIDEWAYS) > panel_bottom
    # A phone on its side narrower than that: the sheet is the whole width; the toast is off both
    # sides' notches and the home indicator.
    sheet = _only(host, "(max-width: 699.98px) and (max-height: 500px)", space)
    for side in ("left", "right", "bottom"):
        assert _px(_last(side, sheet), SIDEWAYS) >= SIDEWAYS[side]


SIDEWAYS_TALL = {"top": 62, "right": 62, "bottom": 21, "left": 62}
SCREEN = 874


def _length(rule: str, prop: str, insets: dict[str, int], **vars_: float) -> float:
    value = _last(prop, rule).replace("100dvh", f"{SCREEN}px")
    return _px(value, insets, **vars_)


def _sheet_foot(insets: dict[str, int], phone: bool, tv_bar: bool) -> float:
    """Where the search's sheet ends, counted down from the top of the window."""
    media = PHONE if phone else WIDE
    search, remote = CSS / "_watch_search.css", CSS / "_tv_remote.css"
    base = _of(".watch-sheet", None, search) + _of(".watch-sheet", media, search)
    rule = base
    if tv_bar:
        rule = _of("html.has-tv-mini .watch-sheet", media, remote)
    top = _length(base, "top", insets, nav_h=_nav_h(insets, phone), seen_top=0)
    return top + _length(rule, "max-height", insets, seen=SCREEN)


WIDE_INSETS = [SIDEWAYS_TALL, UPRIGHT]


@pytest.mark.parametrize(("phone", "insets"), [(p, i) for p in (False, True) for i in WIDE_INSETS])
def test_the_search_sheet_ends_where_it_did_whatever_the_top_inset_pushes_it_down(
    phone, insets
) -> None:
    level = {**insets, "top": 0}
    assert _sheet_foot(insets, phone, False) == _sheet_foot(level, phone, False)


@pytest.mark.parametrize(("phone", "insets"), [(p, i) for p in (False, True) for i in WIDE_INSETS])
def test_the_search_sheet_ends_above_the_home_indicator_with_its_rounded_edge_on_screen(
    phone, insets
) -> None:
    assert _sheet_foot(insets, phone, False) <= SCREEN - max(16, insets["bottom"])


@pytest.mark.parametrize(("phone", "insets"), [(p, i) for p in (False, True) for i in WIDE_INSETS])
def test_the_search_sheet_stays_above_the_tv_bar_however_far_the_insets_lift_it(
    phone, insets
) -> None:
    lifted = max(0, insets["bottom"] - (8 if phone else 16))
    assert _sheet_foot(insets, phone, True) <= _sheet_foot(NO_INSETS, phone, True) - lifted


@pytest.mark.parametrize("insets", [NO_INSETS, UPRIGHT])
@pytest.mark.parametrize("media", [None, PHONE])
def test_what_the_tv_bar_stands_over_can_be_scrolled_clear_of_it(insets, media) -> None:
    remote = CSS / "_tv_remote.css"
    bar = _px(
        _last("bottom", _of(".tv-mini", media, remote) or _of(".tv-mini", None, remote)), insets
    )
    body = _of("html.has-tv-mini:not(.is-tv-mini-leaving) body", media, remote)
    body = body or _of("html.has-tv-mini:not(.is-tv-mini-leaving) body", None, remote)
    assert _px(_last("padding-bottom", body), insets) - bar >= 66
    assert (
        _px(_last("scroll-padding-bottom", _of("html.has-tv-mini", media, remote)), insets) - bar
        >= 74
    )


def test_the_phone_storage_toasts_start_below_the_notch() -> None:
    toast = _of("html.has-space body .ui-toast-host", PHONE, CSS / "_watch_space.css")
    top = _px(_last("--toast-top", toast), UPRIGHT)
    assert top >= UPRIGHT["top"] + 12
    assert _px(_last("--toast-top", toast), NO_INSETS) == 60


@pytest.mark.parametrize("insets", [NO_INSETS, UPRIGHT])
@pytest.mark.parametrize("media", [None, PHONE])
def test_the_foot_of_an_open_title_stays_clear_of_the_tv_bar_over_it(insets, media) -> None:
    remote = CSS / "_tv_remote.css"
    bar_rule = _of("html.has-ttl .tv-mini", media, remote) or _of(
        "html.has-ttl .tv-mini", None, remote
    )
    bar = _px(_last("bottom", bar_rule), insets)
    page = _of("html.has-ttl.has-tv-mini .ttl", None, remote)
    assert _px(_last("padding-bottom", page), insets) - bar >= 82
    assert _px(_last("scroll-padding-bottom", page), insets) - bar >= 82
    assert _px(_last("padding-bottom", page), NO_INSETS) == 98
