"""The shared look of buttons and the sign-in pages: colours that keep their contrast, and sizes that fit a finger."""

from __future__ import annotations

import re

from tests.unit.web._css import contrast, px, rgb, rules, style, token

WHITE = (255.0, 255.0, 255.0)


def _var(body: dict[str, str], prop: str) -> str:
    return re.fullmatch(r"var\((--[\w-]+)\)", body[prop])[1]  # type: ignore[index]


def _on(tint: str, surface: str) -> tuple[float, ...]:
    """The colour of the tint token laid over the surface token."""
    *channels, alpha = rgb(token(tint))
    return tuple(
        c * alpha + u * (1 - alpha) for c, u in zip(channels, rgb(token(surface)), strict=True)
    )


def test_white_text_keeps_aa_on_a_primary_button_under_the_pointer() -> None:
    for sheet, button in (("_buttons.css", ".btn--primary"), ("_login.css", ".login-btn")):
        for state, media in (("", None), (":hover", "(hover: hover)")):
            fill = rgb(token(_var(style(button + state, sheet, media), "background")))
            assert contrast(WHITE, fill) >= 4.5, button + state


def test_blue_text_keeps_aa_on_its_tint_over_every_surface_a_button_sits_on() -> None:
    wearers = {
        ".btn--accent-soft": "--accent-text",
    }
    for selector, colour in wearers.items():
        body = style(selector, "_buttons.css")
        assert _var(body, "color") == colour, selector
        for surface in ("--s1", "--s2", "--s3", "--s4"):
            ratio = contrast(rgb(token(colour)), _on(_var(body, "background"), surface))
            assert ratio >= 4.5, f"{selector} over {surface}"


def test_a_button_is_reached_from_44px_on_tablets_and_touch_screens_without_growing() -> None:
    query = "(min-width: 700px) and (max-width: 1023.98px), (pointer: coarse)"
    # Half of what the button lacks to 44px, above and below, whatever its size.
    assert "(100% - 44px) / 2" in style(".btn::after", "_buttons.css", query)["inset"]
    assert "min-height" not in style(".btn", "_buttons.css", query)


def test_each_pane_view_ends_with_room_under_its_last_card_and_the_home_indicator() -> None:
    padding = style(".you-view", "_you.css")["padding"]
    room = re.search(r"calc\((\d+)px \+ env\(safe-area-inset-bottom, 0px\)\)$", padding)
    assert room and int(room[1]) >= 24, padding
    # A page with a body of its own scrolls in it: the room is at that body's end.
    body = "#you .stx__body:not(.bd)"
    wide = style(body, "_panel_parts.css")["padding"].removesuffix(" !important")
    assert px(wide.split()[-1]) >= 24, wide
    phone = "(max-width: 699.98px)"
    narrow = style(body, "_panel_parts.css", phone)["padding"]
    assert re.search(r"calc\((?:[3-9]\d|\d{3})px \+ var\(--foot\)\)", narrow), narrow
    foot = style("html.has-you", "_panel_parts.css", phone)["--foot"]
    assert foot == "env(safe-area-inset-bottom, 0px)"
    # Profile takes none of it back.
    assert not [
        sels
        for _, sels, decls in rules("_panel_profile.css")
        if any(s.endswith((".you-view", ".stx__body")) for s in sels)
        and any(k.startswith("padding") for k in decls)
    ]
