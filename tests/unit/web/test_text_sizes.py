"""Text follows the browser's own text size: outside the TV's pages, which have no such setting,
and the mails, a size of text is written in rem, never in px."""

from __future__ import annotations

import re

from tests.unit.web._css import CSS_DIR, rules, style

# Drawn as pictures though CSS sizes them as text: these keep px.
_PICTURE = re.compile(
    r"(\.ico\b|^svg\b|__ico\b|__icon\b|-icon\b|__chev\b|-chev\b|__arrow\b|-arrow\b|-glyph\b"
    r"|__i\b|avatar\b|\.brand\b|\.login-brand\b|\.dlg-letter\b|__mark\b)"
)
# A px that stands for a size by itself, not one taken off a width inside a sum, and not the
# 16px floor that keeps a phone from zooming into a field.
_ARITHMETIC = re.compile(r"max\(16px, calc\([^()]*\)\)|[-+*] *[\d.]+px|[\d.]+px *[-+*] ")
_PX = re.compile(r"(?<![\w.-])(?!0px)[\d.]+px")


def _subject(selector: str) -> str:
    return re.split(r"[ >+~](?![^()]*\))", selector)[-1]


def test_no_text_in_the_app_is_sized_in_px():
    fixed = []
    for sheet in sorted(CSS_DIR.glob("*.css")):
        if sheet.name.startswith("tv"):
            continue
        for _where, selectors, declarations in rules(sheet.name):
            if all(_PICTURE.search(_subject(s)) for s in selectors):
                continue
            for prop in ("font", "font-size", "line-height"):
                value = declarations.get(prop, "")
                if _PX.search(_ARITHMETIC.sub("", value)):
                    fixed.append(f"{sheet.name}: {', '.join(selectors)} {{ {prop}: {value} }}")
    assert not fixed, "write it in rem, as calc(13rem / 17):\n" + "\n".join(fixed)


def test_the_root_follows_the_browsers_text_size():
    # A px size here would hold every rem still.
    assert style("html", "_base.css")["font-size"] == "106.25%"
