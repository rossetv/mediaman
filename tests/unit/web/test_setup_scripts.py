"""The pages that draw setup's parts load every script those parts call into."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

import mediaman.web
from mediaman.web.bundles import BUNDLES

_WEB = Path(mediaman.web.__file__).parent
_SETUP_PAGE = list(BUNDLES["setup.js"])
_PANE = re.findall(
    r"/static/(js/[\w./-]+\.js)", (_WEB / "templates/panes/_settings.html").read_text()
)
#: What a part calls of its own and Downloading's, and where each is given.
_CALLS = (
    (r"(?<![\w.'\"/])(?:MM\.)?setup\.([A-Za-z]\w*)", r"setup\.{}\s*=(?!=)"),
    (r"MM\.settings\.(\w+)", r"MM\.settings\.{}\s*=(?!=)"),
)


def _code(name: str) -> str:
    text = (_WEB / "static" / name).read_text(encoding="utf-8")
    return re.sub(r"/\*.*?\*/|(?<![:'\"])//[^\n]*", "", text, flags=re.DOTALL)


@pytest.mark.parametrize("scripts", [_SETUP_PAGE, _PANE], ids=["setup page", "settings pane"])
def test_every_part_a_page_loads_finds_what_it_calls(scripts):
    loaded = {name: _code(name) for name in scripts}
    everything = "\n".join(loaded.values())
    parts = [name for name in loaded if name.startswith("js/setup/")]
    assert parts
    missing = {
        (name, called)
        for name in parts
        for call, given in _CALLS
        for called in re.findall(call, loaded[name])
        if not re.search(given.format(called), everything)
    }
    assert missing == set()
