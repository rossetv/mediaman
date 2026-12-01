"""The page scripts build elements with the one helper core/dom.js gives, MM.dom.el, rather than
each keeping a copy of its own that drifts from the rest."""

from __future__ import annotations

import json
import re
from pathlib import Path

from tests.helpers.node_batch import run_node

JS = Path(__file__).resolve().parents[3] / "src/mediaman/web/static/js"
HARNESS = Path(__file__).parent / "js" / "dom_el_harness.js"
# The TV app is its own bundle of old-browser scripts without core/dom.js.
PAGE_SCRIPTS = [p for p in JS.rglob("*.js") if p.parts[-2] != "tv" and p.name != "tv.js"]


def test_no_page_script_but_core_dom_defines_its_own_element_builder() -> None:
    copies = [
        p.relative_to(JS).as_posix()
        for p in PAGE_SCRIPTS
        if re.search(r"function el\(", p.read_text(encoding="utf-8"))
    ]
    assert copies == []


def test_the_element_helper_writes_a_zero_and_leaves_out_what_is_false_or_missing() -> None:
    result = run_node(HARNESS)
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    assert out["zero"] == {"text": "0", "kids": 1, "attrs": {"class": "n"}, "cls": "n"}
    assert [(f["text"], f["kids"]) for f in out["falsy"]] == [("", 0)] * 4
    assert (out["kids"]["text"], out["kids"]["kids"]) == ("a0kid", 3)
    assert out["attrs"]["attrs"] == {"href": "/x", "tabindex": "0"}
