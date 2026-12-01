"""The page scripts build elements with the one helper core/dom.js gives, MM.dom.el, rather than
each keeping a copy of its own that drifts from the rest."""

from __future__ import annotations

import re
from pathlib import Path

JS = Path(__file__).resolve().parents[3] / "src/mediaman/web/static/js"
# The TV app is its own bundle of old-browser scripts without core/dom.js.
PAGE_SCRIPTS = [p for p in JS.rglob("*.js") if p.parts[-2] != "tv" and p.name != "tv.js"]
# A function that makes an element of a tag it is given, and sets its class.
BUILDER = re.compile(
    r"function \w+\((\w+), \w+[^)]*\) \{\s*var \w+ = document\.createElement\(\1\);"
    r"\s*if \(\w+\) \w+\.className"
)


def test_no_page_script_but_core_dom_defines_its_own_element_builder() -> None:
    copies = [
        p.relative_to(JS).as_posix()
        for p in PAGE_SCRIPTS
        if BUILDER.search(p.read_text(encoding="utf-8"))
        or re.search(r"function el\(", p.read_text(encoding="utf-8"))
    ]
    assert copies == []

